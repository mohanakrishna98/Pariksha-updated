"""Who is calling, and what may they see? Every tenant lookup goes through this module."""
import re

import jwt
from quart import request
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tenancy import db
from tenancy.errors import ApiError
from tenancy.models import Organization, OrgMember, Project, Release, Role, RunClaim, User, Workspace, WorkspaceMember

NONE, VIEW, READ_WRITE = "none", "view", "read_write"
LEVELS = (NONE, VIEW, READ_WRITE)
RESOURCES = ("projects", "releases", "test_runs", "members")


def _permissions(projects, releases, test_runs):
    return {"projects": projects, "releases": releases, "test_runs": test_runs, "members": VIEW}


DEFAULT_ROLES = {
    "Project Manager": _permissions(READ_WRITE, READ_WRITE, VIEW),
    "QA Manager": _permissions(READ_WRITE, READ_WRITE, READ_WRITE),
    "QA Lead": _permissions(VIEW, READ_WRITE, READ_WRITE),
    "QA Analyst": _permissions(VIEW, VIEW, READ_WRITE),
}
ADMIN_PERMISSIONS = {resource: READ_WRITE for resource in RESOURCES}


async def current_user(session: AsyncSession) -> User:
    """Verify the bearer token signed by BuildAI's server and load (or create) its user."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(401, "A bearer token is required")
    try:
        claims = jwt.decode(
            token.strip(), db.jwt_secret(), algorithms=["HS256"], options={"require": ["exp", "sub", "email"]}
        )
    except jwt.PyJWTError:
        raise ApiError(401, "Invalid or expired token") from None

    user_id = claims["sub"]
    email = str(claims["email"] or "").strip().lower()
    if not user_id or not email:
        raise ApiError(401, "Invalid or expired token")
    # Invitations are matched by email, so an unverified address could hijack one.
    if claims.get("email_verified") is not True:
        raise ApiError(403, "Email address is not verified")
    name = str(claims.get("name") or "")[:200]

    user = await session.get(User, user_id)
    if user is None:
        try:
            async with session.begin_nested():
                user = User(id=user_id, email=email, name=name)
                session.add(user)
        except IntegrityError:  # a parallel first request created it
            user = await session.get(User, user_id)
            if user is None:
                raise
    if user.email != email or user.name != name:
        user.email, user.name = email, name
    return user


# People outside an organization or workspace get 404, never 403, so they cannot
# even learn that an ID exists. 403 is only for insiders whose role is too weak.

def require(role: Role, resource: str, level: str) -> None:
    if role.is_admin:
        return
    if LEVELS.index(role.permissions.get(resource, NONE)) < LEVELS.index(level):
        raise ApiError(403, f"Your role does not allow {level} access to {resource}")


async def get_organization(session, user, org_id, *, admin=False) -> tuple[Organization, Role]:
    row = (await session.execute(
        select(Organization, Role)
        .join(OrgMember, and_(OrgMember.org_id == Organization.id, OrgMember.user_id == user.id))
        .join(Role, Role.id == OrgMember.role_id)
        .where(Organization.id == org_id)
    )).first()
    if row is None:
        raise ApiError(404, "Organization not found")
    if admin and not row.Role.is_admin:
        raise ApiError(403, "Only an organization Admin can do this")
    return row.Organization, row.Role


def visible_workspaces(user):
    """Workspaces the user was added to, plus every workspace of organizations they administer."""
    return (
        select(Workspace, Role)
        .select_from(Workspace)
        .join(OrgMember, and_(OrgMember.org_id == Workspace.org_id, OrgMember.user_id == user.id))
        .join(Role, Role.id == OrgMember.role_id)
        .outerjoin(
            WorkspaceMember,
            and_(WorkspaceMember.workspace_id == Workspace.id, WorkspaceMember.user_id == user.id),
        )
        .where(or_(Role.is_admin, WorkspaceMember.user_id.is_not(None)))
    )


async def get_workspace(session, user, workspace_id, *, admin=False) -> tuple[Workspace, Role]:
    row = (await session.execute(visible_workspaces(user).where(Workspace.id == workspace_id))).first()
    if row is None:
        raise ApiError(404, "Workspace not found")
    if admin and not row.Role.is_admin:
        raise ApiError(403, "Only an organization Admin can do this")
    return row.Workspace, row.Role


async def get_project(session, user, project_id, resource="projects", level=VIEW) -> tuple[Project, Workspace, Role]:
    row = (await session.execute(
        visible_workspaces(user)
        .add_columns(Project)
        .join(Project, Project.workspace_id == Workspace.id)
        .where(Project.id == project_id)
    )).first()
    if row is None:
        raise ApiError(404, "Project not found")
    require(row.Role, resource, level)
    return row.Project, row.Workspace, row.Role


async def get_release(session, user, release_id, level=VIEW) -> Release:
    row = (await session.execute(
        visible_workspaces(user)
        .add_columns(Release)
        .join(Project, Project.workspace_id == Workspace.id)
        .join(Release, Release.project_id == Project.id)
        .where(Release.id == release_id)
    )).first()
    if row is None:
        raise ApiError(404, "Release not found")
    require(row.Role, "releases", level)
    return row.Release


async def authorize_execution(payload) -> str | None:
    """Check that the caller may run tests in payload['projectId'].

    Returns the organization ID, or None when tenancy is switched off. The database
    session is closed before returning, so long test runs do not hold a connection.
    """
    if not db.enabled():
        return None
    payload = payload if isinstance(payload, dict) else {}
    async with db.session() as session, session.begin():
        user = await current_user(session)
        project_id = payload.get("projectId")
        if not isinstance(project_id, str) or not project_id:
            raise ApiError(400, "'projectId' is required")
        _, workspace, _ = await get_project(session, user, project_id, "test_runs", READ_WRITE)
        if payload.get("runId"):
            await _claim_run(session, payload["runId"], project_id)
        return workspace.org_id


async def _claim_run(session, run_id, project_id) -> None:
    # The ID is placed in a BuildAI URL, so reject characters such as "/", "?" and "%".
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(run_id)):
        raise ApiError(400, "'runId' is invalid")
    # Different spellings of one UUID must share a claim.
    key = str(run_id).lower().replace("-", "")
    claim = await session.get(RunClaim, key)
    if claim is None:
        try:
            async with session.begin_nested():
                claim = RunClaim(run_id=key, project_id=project_id)
                session.add(claim)
        except IntegrityError:
            claim = await session.get(RunClaim, key)
    if claim is None or claim.project_id != project_id:
        raise ApiError(404, "Run not found")
