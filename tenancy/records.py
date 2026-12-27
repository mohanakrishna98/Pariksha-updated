"""Shared project data: test cases, test runs, issues and knowledge-base documents.

Each record belongs to one project and version (release). The fields inside are the
app's own and are returned unchanged, so existing pages can keep using them.
"""
from quart import request
from sqlalchemy import select

from tenancy.access import READ_WRITE, VIEW, get_project, visible_workspaces, require
from tenancy.errors import ApiError
from tenancy.models import Project, Record, Release, Workspace
from tenancy.routes import _body, endpoint

# URL segment -> permission that guards it
KINDS = {
    "test-cases": "test_cases",
    "test-runs": "test_runs",
    "issues": "issues",
    "knowledge-base": "knowledge_base",
}
# Set by the server; values sent by the app are ignored.
SERVER_FIELDS = {"id", "projectId", "versionId", "createdBy", "createdAt", "updatedAt"}


def _fields(body: dict) -> dict:
    return {key: value for key, value in body.items() if key not in SERVER_FIELDS}


def _record(record: Record) -> dict:
    return {
        **record.data, "id": record.id, "projectId": record.project_id, "versionId": record.release_id,
        "createdBy": record.created_by, "createdAt": record.created_at.isoformat(),
        "updatedAt": record.updated_at.isoformat(),
    }


async def _get_record(session, user, kind, record_id, level) -> Record:
    row = (await session.execute(
        visible_workspaces(user)
        .add_columns(Record)
        .join(Project, Project.workspace_id == Workspace.id)
        .join(Record, Record.project_id == Project.id)
        .where(Record.id == record_id, Record.kind == kind)
    )).first()
    if row is None:
        raise ApiError(404, "Not found")
    require(row.Role, KINDS[kind], level)
    return row.Record


def _register(kind: str) -> None:
    resource = KINDS[kind]
    name = kind.replace("-", "_")

    async def list_records(session, user, project_id):
        await get_project(session, user, project_id, resource, VIEW)
        filters = request.args.to_dict()
        query = select(Record).where(Record.project_id == project_id, Record.kind == kind)
        if "versionId" in filters:
            query = query.where(Record.release_id == filters.pop("versionId"))
        records = await session.scalars(query.order_by(Record.created_at, Record.id))
        return [
            _record(record) for record in records
            if all(record.data.get(key) == value for key, value in filters.items())
        ]

    async def create_record(session, user, project_id):
        await get_project(session, user, project_id, resource, READ_WRITE)
        body = await _body()
        release_id = body.get("versionId")
        if not isinstance(release_id, str) or not await session.scalar(
            select(Release.id).where(Release.id == release_id, Release.project_id == project_id)
        ):
            raise ApiError(400, "'versionId' must be a version of this project")
        record = Record(
            kind=kind, project_id=project_id, release_id=release_id, data=_fields(body), created_by=user.id
        )
        session.add(record)
        await session.flush()
        return _record(record)

    async def read_record(session, user, record_id):
        return _record(await _get_record(session, user, kind, record_id, VIEW))

    async def update_record(session, user, record_id):
        record = await _get_record(session, user, kind, record_id, READ_WRITE)
        changes = _fields(await _body())
        # Lock and reload, so two people editing different fields do not undo each other.
        await session.refresh(record, with_for_update=True)
        record.data = {**record.data, **changes}
        await session.flush()
        return _record(record)

    async def delete_record(session, user, record_id):
        await session.delete(await _get_record(session, user, kind, record_id, READ_WRITE))

    for handler, path, method, status in (
        (list_records, f"/projects/<project_id>/{kind}", "GET", 200),
        (create_record, f"/projects/<project_id>/{kind}", "POST", 201),
        (read_record, f"/{kind}/<record_id>", "GET", 200),
        (update_record, f"/{kind}/<record_id>", "PATCH", 200),
        (delete_record, f"/{kind}/<record_id>", "DELETE", 204),
    ):
        handler.__name__ = f"{handler.__name__}_{name}"
        endpoint(path, method, status)(handler)


for _kind in KINDS:
    _register(_kind)
