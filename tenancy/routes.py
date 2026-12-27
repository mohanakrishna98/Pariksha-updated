import hashlib
import secrets
from datetime import timedelta
from functools import wraps

from quart import Blueprint, jsonify, request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from tenancy import db
from tenancy.access import (
    ADMIN_PERMISSIONS, DEFAULT_ROLES, LEVELS, NONE, READ_WRITE, RESOURCES, VIEW,
    authenticate, current_user, get_organization, get_project, get_release, get_workspace, require, visible_workspaces,
)
from tenancy.errors import ApiError
from tenancy.models import (
    Invitation, InvitationWorkspace, Organization, OrgMember, Project, Release, Role, User, Workspace,
    WorkspaceMember, utcnow,
)

INVITATION_LIFETIME = timedelta(days=7)
PROJECT_STATUSES = ("active", "draft", "completed", "archived")
RELEASE_STATUSES = ("draft", "active", "in_testing", "released", "archived")
# The app's extra version fields, stored as sent.
RELEASE_DETAILS = (
    "releaseDeploymentDates", "uatDates", "regressionTestingDates",
    "extractedUsers", "extractedFunctionalities", "extractedProcesses",
)

api = Blueprint("tenancy", __name__, url_prefix="/api/v1")


def endpoint(path: str, method: str = "GET", status: int = 200):
    """Register a handler that runs as an authenticated user inside one transaction."""
    def decorate(handler):
        @wraps(handler)
        async def view(**ids):
            profile = await authenticate()
            try:
                async with db.session() as session, session.begin():
                    user = await current_user(session, profile)
                    result = await handler(session, user, **ids)
            except IntegrityError:
                raise ApiError(409, "This conflicts with existing data") from None
            return ("", 204) if result is None else (jsonify(result), status)
        api.add_url_rule(path, view_func=view, methods=[method])
        return view
    return decorate


# --- Input and output helpers ---------------------------------------------

async def _body() -> dict:
    body = await request.get_json(force=True, silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "A JSON object is required")
    return body


def _text(body: dict, key: str, *, required=True, limit=200) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or "\x00" in value or len(value) > limit:
        raise ApiError(400, f"'{key}' must be text of at most {limit} characters")
    if required and not value.strip():
        raise ApiError(400, f"'{key}' is required")
    return value.strip()


def _status(body: dict, allowed: tuple[str, ...], default: str) -> str:
    status = body.get("status", default)
    if status not in allowed:
        raise ApiError(400, f"'status' must be one of {', '.join(allowed)}")
    return status


def _parse_permissions(value) -> dict:
    if not isinstance(value, dict):
        raise ApiError(400, "'permissions' must be an object")
    for resource, level in value.items():
        if resource not in RESOURCES:
            raise ApiError(400, f"Unknown resource '{resource}'; use {', '.join(RESOURCES)}")
        if level not in LEVELS:
            raise ApiError(400, f"Unknown access level for '{resource}'; use {', '.join(LEVELS)}")
        if resource == "members" and level == READ_WRITE:
            raise ApiError(400, "Only the Admin role can manage members")
    return value


def _role(role: Role) -> dict:
    return {
        "id": role.id,
        "name": role.name,
        "isAdmin": role.is_admin,
        "permissions": ADMIN_PERMISSIONS if role.is_admin else {r: role.permissions.get(r, NONE) for r in RESOURCES},
    }


def _organization(org: Organization, role: Role) -> dict:
    return {"id": org.id, "name": org.name, "role": _role(role)}


def _workspace(workspace: Workspace, role: Role) -> dict:
    return {
        "id": workspace.id, "organizationId": workspace.org_id, "name": workspace.name,
        "permissions": _role(role)["permissions"],
    }


def _project(project: Project) -> dict:
    return {
        "id": project.id, "workspaceId": project.workspace_id, "name": project.name,
        "description": project.description, "status": project.status, "createdAt": project.created_at.isoformat(),
    }


def _release(release: Release) -> dict:
    return {
        **(release.details or {}),
        "id": release.id, "projectId": release.project_id, "name": release.name,
        "description": release.description, "status": release.status, "createdAt": release.created_at.isoformat(),
    }


def _release_details(body: dict) -> dict:
    return {key: body[key] for key in RELEASE_DETAILS if key in body}


def _member(user: User, role: Role) -> dict:
    return {"userId": user.id, "email": user.email, "name": user.name, "role": {"id": role.id, "name": role.name}}


async def _apply_details(item, statuses) -> None:
    body = await _body()
    if "name" in body:
        item.name = _text(body, "name")
    if "description" in body:
        item.description = _text(body, "description", required=False, limit=10_000)
    item.status = _status(body, statuses, item.status)


# --- The signed-in user ----------------------------------------------------

@endpoint("/me")
async def me(session, user):
    return {"id": user.id, "email": user.email, "name": user.name}


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


@endpoint("/invitations/accept", "POST")
async def accept_invitation(session, user):
    """Join with the one-time code from an Admin. The code, not the email, is the proof."""
    code = _text(await _body(), "code")
    # Locked so that accepting cannot overlap with an Admin revoking it.
    invitation = await session.scalar(
        select(Invitation)
        .where(Invitation.code_hash == _hash_code(code), Invitation.expires_at > utcnow())
        .with_for_update()
    )
    if invitation is None:
        raise ApiError(404, "This invitation is not valid or has expired")
    workspace_ids = list(await session.scalars(
        select(InvitationWorkspace.workspace_id).where(InvitationWorkspace.invitation_id == invitation.id)
    ))
    session.add(OrgMember(org_id=invitation.org_id, user_id=user.id, role_id=invitation.role_id))
    await session.flush()
    session.add_all(
        WorkspaceMember(org_id=invitation.org_id, workspace_id=workspace_id, user_id=user.id)
        for workspace_id in workspace_ids
    )
    await session.delete(invitation)
    await session.flush()
    return _organization(*await get_organization(session, user, invitation.org_id))


# --- Organizations ---------------------------------------------------------

@endpoint("/organizations", "POST", 201)
async def create_organization(session, user):
    org = Organization(name=_text(await _body(), "name"))
    session.add(org)
    await session.flush()
    admin = Role(org_id=org.id, name="Admin", is_admin=True, permissions=ADMIN_PERMISSIONS)
    session.add(admin)
    session.add_all(Role(org_id=org.id, name=name, permissions=p) for name, p in DEFAULT_ROLES.items())
    await session.flush()
    session.add(OrgMember(org_id=org.id, user_id=user.id, role_id=admin.id))
    return _organization(org, admin)


@endpoint("/organizations")
async def list_organizations(session, user):
    rows = await session.execute(
        select(Organization, Role)
        .join(OrgMember, OrgMember.org_id == Organization.id)
        .join(Role, Role.id == OrgMember.role_id)
        .where(OrgMember.user_id == user.id)
        .order_by(Organization.name)
    )
    return [_organization(row.Organization, row.Role) for row in rows]


@endpoint("/organizations/<org_id>")
async def read_organization(session, user, org_id):
    return _organization(*await get_organization(session, user, org_id))


@endpoint("/organizations/<org_id>", "PATCH")
async def update_organization(session, user, org_id):
    org, role = await get_organization(session, user, org_id, admin=True)
    org.name = _text(await _body(), "name")
    return _organization(org, role)


# --- Roles (Admin only) ----------------------------------------------------

async def _get_role(session, org_id, role_id) -> Role:
    role = await session.scalar(select(Role).where(Role.org_id == org_id, Role.id == role_id))
    if role is None:
        raise ApiError(404, "Role not found")
    return role


async def _get_custom_role(session, org_id, role_id) -> Role:
    role = await _get_role(session, org_id, role_id)
    if role.is_admin:
        raise ApiError(400, "The Admin role cannot be changed or deleted")
    return role


@endpoint("/organizations/<org_id>/roles")
async def list_roles(session, user, org_id):
    await get_organization(session, user, org_id, admin=True)
    return [_role(r) for r in await session.scalars(select(Role).where(Role.org_id == org_id).order_by(Role.name))]


@endpoint("/organizations/<org_id>/roles", "POST", 201)
async def create_role(session, user, org_id):
    await get_organization(session, user, org_id, admin=True)
    body = await _body()
    role = Role(
        org_id=org_id, name=_text(body, "name"), is_admin=False,
        permissions=_parse_permissions(body.get("permissions")),
    )
    session.add(role)
    await session.flush()
    return _role(role)


@endpoint("/organizations/<org_id>/roles/<role_id>", "PATCH")
async def update_role(session, user, org_id, role_id):
    await get_organization(session, user, org_id, admin=True)
    role = await _get_custom_role(session, org_id, role_id)
    body = await _body()
    if "name" in body:
        role.name = _text(body, "name")
    if "permissions" in body:
        role.permissions = {**role.permissions, **_parse_permissions(body["permissions"])}
    return _role(role)


@endpoint("/organizations/<org_id>/roles/<role_id>", "DELETE")
async def delete_role(session, user, org_id, role_id):
    await get_organization(session, user, org_id, admin=True)
    # A role still held by a member or invitation is protected by its foreign key (409).
    await session.delete(await _get_custom_role(session, org_id, role_id))


# --- Organization members (Admin only) --------------------------------------

@endpoint("/organizations/<org_id>/members")
async def list_members(session, user, org_id):
    await get_organization(session, user, org_id, admin=True)
    rows = await session.execute(
        select(User, Role)
        .join(OrgMember, OrgMember.user_id == User.id)
        .join(Role, Role.id == OrgMember.role_id)
        .where(OrgMember.org_id == org_id)
        .order_by(User.email)
    )
    return [_member(row.User, row.Role) for row in rows]


async def _get_member(session, org_id, user_id) -> OrgMember:
    member = await session.get(OrgMember, (org_id, user_id))
    if member is None:
        raise ApiError(404, "Member not found")
    return member


async def _keep_an_admin(session, org_id, member: OrgMember) -> None:
    """Refuse to remove or demote the last Admin. Call with the organization locked."""
    admin_ids = list(await session.scalars(
        select(OrgMember.user_id)
        .join(Role, Role.id == OrgMember.role_id)
        .where(OrgMember.org_id == org_id, Role.is_admin)
    ))
    if admin_ids == [member.user_id]:
        raise ApiError(409, "An organization must keep at least one Admin")


async def _lock_organization(session, org_id) -> None:
    await session.execute(select(Organization.id).where(Organization.id == org_id).with_for_update())


@endpoint("/organizations/<org_id>/members/<user_id>", "PATCH")
async def change_member_role(session, user, org_id, user_id):
    await get_organization(session, user, org_id, admin=True)
    role = await _get_role(session, org_id, _text(await _body(), "roleId"))
    await _lock_organization(session, org_id)
    member = await _get_member(session, org_id, user_id)
    if not role.is_admin:
        await _keep_an_admin(session, org_id, member)
    member.role_id = role.id
    return _member(await session.get(User, user_id), role)


@endpoint("/organizations/<org_id>/members/<user_id>", "DELETE")
async def remove_member(session, user, org_id, user_id):
    """Remove someone from the organization and, by cascade, from all of its workspaces."""
    await get_organization(session, user, org_id, admin=True)
    await _lock_organization(session, org_id)
    member = await _get_member(session, org_id, user_id)
    await _keep_an_admin(session, org_id, member)
    await session.delete(member)


# --- Invitations (Admin only) ----------------------------------------------

def _invitation(invitation: Invitation, workspace_ids) -> dict:
    return {
        "id": invitation.id, "email": invitation.email, "roleId": invitation.role_id,
        "workspaceIds": sorted(workspace_ids), "expiresAt": invitation.expires_at.isoformat(),
    }


@endpoint("/organizations/<org_id>/invitations")
async def list_invitations(session, user, org_id):
    await get_organization(session, user, org_id, admin=True)
    workspaces: dict[str, list[str]] = {}
    for link in await session.scalars(select(InvitationWorkspace).where(InvitationWorkspace.org_id == org_id)):
        workspaces.setdefault(link.invitation_id, []).append(link.workspace_id)
    invitations = await session.scalars(
        select(Invitation).where(Invitation.org_id == org_id).order_by(Invitation.email)
    )
    return [_invitation(i, workspaces.get(i.id, [])) for i in invitations]


@endpoint("/organizations/<org_id>/invitations", "POST", 201)
async def invite(session, user, org_id):
    """Create an invitation. Its code is shown only in this response; inviting the
    same address again replaces the earlier invitation and its code."""
    await get_organization(session, user, org_id, admin=True)
    body = await _body()
    email = _text(body, "email", limit=320).lower()
    if "@" not in email:
        raise ApiError(400, "'email' must be an email address")
    role = await _get_role(session, org_id, _text(body, "roleId"))

    requested = body.get("workspaceIds", [])
    if not isinstance(requested, list) or not all(isinstance(item, str) for item in requested):
        raise ApiError(400, "'workspaceIds' must be a list of IDs")
    workspace_ids = set(await session.scalars(
        select(Workspace.id).where(Workspace.org_id == org_id, Workspace.id.in_(requested))
    ))
    if workspace_ids != set(requested):
        raise ApiError(404, "Workspace not found")

    if await session.scalar(
        select(OrgMember.user_id).join(User, User.id == OrgMember.user_id)
        .where(OrgMember.org_id == org_id, User.email == email)
    ):
        raise ApiError(409, "This person is already a member; add them to the workspace instead")

    await session.execute(delete(Invitation).where(Invitation.org_id == org_id, Invitation.email == email))
    code = secrets.token_urlsafe(24)
    invitation = Invitation(
        org_id=org_id, email=email, role_id=role.id, code_hash=_hash_code(code), expires_at=utcnow() + INVITATION_LIFETIME
    )
    session.add(invitation)
    await session.flush()
    session.add_all(
        InvitationWorkspace(org_id=org_id, invitation_id=invitation.id, workspace_id=workspace_id)
        for workspace_id in workspace_ids
    )
    return {**_invitation(invitation, workspace_ids), "code": code}


@endpoint("/organizations/<org_id>/invitations/<invitation_id>", "DELETE")
async def revoke_invitation(session, user, org_id, invitation_id):
    await get_organization(session, user, org_id, admin=True)
    invitation = await session.scalar(
        select(Invitation).where(Invitation.org_id == org_id, Invitation.id == invitation_id).with_for_update()
    )
    if invitation is None:
        raise ApiError(404, "Invitation not found")
    await session.delete(invitation)


# --- Workspaces --------------------------------------------------------------

@endpoint("/organizations/<org_id>/workspaces")
async def list_workspaces(session, user, org_id):
    await get_organization(session, user, org_id)
    rows = await session.execute(
        visible_workspaces(user).where(Workspace.org_id == org_id).order_by(Workspace.name)
    )
    return [_workspace(row.Workspace, row.Role) for row in rows]


@endpoint("/organizations/<org_id>/workspaces", "POST", 201)
async def create_workspace(session, user, org_id):
    _, role = await get_organization(session, user, org_id, admin=True)
    workspace = Workspace(org_id=org_id, name=_text(await _body(), "name"))
    session.add(workspace)
    await session.flush()
    return _workspace(workspace, role)


@endpoint("/workspaces/<workspace_id>")
async def read_workspace(session, user, workspace_id):
    return _workspace(*await get_workspace(session, user, workspace_id))


@endpoint("/workspaces/<workspace_id>", "PATCH")
async def update_workspace(session, user, workspace_id):
    workspace, role = await get_workspace(session, user, workspace_id, admin=True)
    workspace.name = _text(await _body(), "name")
    return _workspace(workspace, role)


@endpoint("/workspaces/<workspace_id>", "DELETE")
async def delete_workspace(session, user, workspace_id):
    workspace, _ = await get_workspace(session, user, workspace_id, admin=True)
    await session.delete(workspace)


@endpoint("/workspaces/<workspace_id>/members")
async def list_workspace_members(session, user, workspace_id):
    _, role = await get_workspace(session, user, workspace_id)
    require(role, "members", VIEW)
    rows = await session.execute(
        select(User, Role)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .join(OrgMember, (OrgMember.org_id == WorkspaceMember.org_id) & (OrgMember.user_id == User.id))
        .join(Role, Role.id == OrgMember.role_id)
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(User.email)
    )
    return [_member(row.User, row.Role) for row in rows]


@endpoint("/workspaces/<workspace_id>/members", "POST", 204)
async def add_workspace_member(session, user, workspace_id):
    """Add an existing organization member; anyone else must be invited."""
    workspace, _ = await get_workspace(session, user, workspace_id, admin=True)
    user_id = _text(await _body(), "userId", limit=255)
    await _get_member(session, workspace.org_id, user_id)
    if await session.get(WorkspaceMember, (workspace_id, user_id)) is None:
        session.add(WorkspaceMember(org_id=workspace.org_id, workspace_id=workspace_id, user_id=user_id))


@endpoint("/workspaces/<workspace_id>/members/<user_id>", "DELETE")
async def remove_workspace_member(session, user, workspace_id, user_id):
    await get_workspace(session, user, workspace_id, admin=True)
    member = await session.get(WorkspaceMember, (workspace_id, user_id))
    if member is None:
        raise ApiError(404, "Member not found")
    await session.delete(member)


# --- Projects ----------------------------------------------------------------

@endpoint("/workspaces/<workspace_id>/projects")
async def list_projects(session, user, workspace_id):
    _, role = await get_workspace(session, user, workspace_id)
    require(role, "projects", VIEW)
    projects = await session.scalars(
        select(Project).where(Project.workspace_id == workspace_id).order_by(Project.name)
    )
    return [_project(project) for project in projects]


@endpoint("/workspaces/<workspace_id>/projects", "POST", 201)
async def create_project(session, user, workspace_id):
    _, role = await get_workspace(session, user, workspace_id)
    require(role, "projects", READ_WRITE)
    body = await _body()
    project = Project(
        workspace_id=workspace_id, name=_text(body, "name"),
        description=_text(body, "description", required=False, limit=10_000),
        status=_status(body, PROJECT_STATUSES, "active"),
    )
    session.add(project)
    await session.flush()
    return _project(project)


@endpoint("/projects/<project_id>")
async def read_project(session, user, project_id):
    project, workspace, role = await get_project(session, user, project_id)
    # BuildAI's server can use these to guard the test cases and results it stores itself.
    return {**_project(project), "organizationId": workspace.org_id, "permissions": _role(role)["permissions"]}


@endpoint("/projects/<project_id>", "PATCH")
async def update_project(session, user, project_id):
    project, _, _ = await get_project(session, user, project_id, level=READ_WRITE)
    await _apply_details(project, PROJECT_STATUSES)
    return _project(project)


@endpoint("/projects/<project_id>", "DELETE")
async def delete_project(session, user, project_id):
    project, _, _ = await get_project(session, user, project_id, level=READ_WRITE)
    await session.delete(project)


# --- Releases ----------------------------------------------------------------

@endpoint("/projects/<project_id>/releases")
async def list_releases(session, user, project_id):
    await get_project(session, user, project_id, "releases", VIEW)
    releases = await session.scalars(
        select(Release).where(Release.project_id == project_id).order_by(Release.created_at)
    )
    return [_release(release) for release in releases]


@endpoint("/projects/<project_id>/releases", "POST", 201)
async def create_release(session, user, project_id):
    await get_project(session, user, project_id, "releases", READ_WRITE)
    body = await _body()
    release = Release(
        project_id=project_id, name=_text(body, "name"),
        description=_text(body, "description", required=False, limit=10_000),
        status=_status(body, RELEASE_STATUSES, "draft"), details=_release_details(body),
    )
    session.add(release)
    await session.flush()
    return _release(release)


@endpoint("/releases/<release_id>")
async def read_release(session, user, release_id):
    return _release(await get_release(session, user, release_id))


@endpoint("/releases/<release_id>", "PATCH")
async def update_release(session, user, release_id):
    release = await get_release(session, user, release_id, READ_WRITE)
    await _apply_details(release, RELEASE_STATUSES)
    release.details = {**(release.details or {}), **_release_details(await _body())}
    return _release(release)


@endpoint("/releases/<release_id>", "DELETE")
async def delete_release(session, user, release_id):
    await session.delete(await get_release(session, user, release_id, READ_WRITE))
