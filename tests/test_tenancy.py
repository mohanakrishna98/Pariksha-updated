import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from sqlalchemy import text

import app as executor
from tenancy import db, identity
from tenancy.models import Base
from tenancy.records import KINDS
from utils.guards import require_web_url, resolve_upload

APP = "app123"


def buildai(request):
    """Stands in for BuildAI's User/me: the token is simply the user's name."""
    assert str(request.url) == f"https://www.buildai.space/api/live_api/apps/{APP}/entities/User/me"
    user = request.headers["Authorization"].removeprefix("Bearer ")
    if user == "expired":
        return httpx.Response(403, json={"error": "Access denied"})
    if user == "outage":
        return httpx.Response(500)
    if user == "nobody":
        return httpx.Response(200, json={"email": "x@example.com"})
    # BuildAI's own admin flag and organization must never matter here.
    return httpx.Response(200, json={
        "id": user, "email": f"{user}@example.com", "firstName": user, "role": "admin", "organizationName": "alice org"})


def fake_client(real=httpx.AsyncClient, **options):
    return real(transport=httpx.MockTransport(buildai), **options)


class TenancyTests(unittest.IsolatedAsyncioTestCase):
    """Runs on a temporary SQLite file, or on TEST_DATABASE_URL (which is wiped) if set."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db.configure(os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{folder.name}/test.db", APP)
        identity._cache.clear()
        fake = patch("tenancy.identity.httpx.AsyncClient", fake_client)
        fake.start()
        self.addCleanup(fake.stop)
        async with db._engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
        await db.create_tables()
        self.client = executor.app.test_client()

    async def asyncTearDown(self):
        await db.dispose()
        db.configure("", "")

    async def call(self, user, method, path, body=None, expect=200, headers=None):
        headers = headers or {"Authorization": f"Bearer {user}"}
        if not path.startswith("/run") and path != "/scan":
            path = f"/api/v1{path}"
        response = await self.client.open(path, method=method, json=body, headers=headers)
        text = await response.get_data(as_text=True)
        self.assertEqual(response.status_code, expect, f"{user} {method} {path}: {text}")
        return await response.get_json() if text else None

    async def organization(self, admin):
        """An organization with one workspace, project and release."""
        org = await self.call(admin, "POST", "/organizations", {"name": f"{admin} org"}, 201)
        workspace = await self.workspace(admin, org["id"])
        roles = await self.call(admin, "GET", f"/organizations/{org['id']}/roles")
        return {"org": org["id"], "roles": {r["name"]: r["id"] for r in roles}, **workspace}

    async def workspace(self, admin, org_id):
        ws = await self.call(admin, "POST", f"/organizations/{org_id}/workspaces", {"name": "WS"}, 201)
        project = await self.call(admin, "POST", f"/workspaces/{ws['id']}/projects", {"name": "P"}, 201)
        release = await self.call(admin, "POST", f"/projects/{project['id']}/releases", {"name": "R1"}, 201)
        records = {}
        for kind in KINDS:
            body = {"versionId": release["id"], "name": kind}
            records[kind] = (await self.call(admin, "POST", f"/projects/{project['id']}/{kind}", body, 201))["id"]
        return {"ws": ws["id"], "project": project["id"], "release": release["id"], "records": records}

    async def join(self, admin, org, user, role="QA Analyst", workspaces=None):
        workspaces = [org["ws"]] if workspaces is None else workspaces
        invitation = await self.call(admin, "POST", f"/organizations/{org['org']}/invitations", {
            "email": f"{user}@example.com", "roleId": org["roles"][role], "workspaceIds": workspaces}, 201)
        await self.call(user, "POST", "/invitations/accept", {"code": invitation["code"]})

    async def assert_workspace_hidden(self, user, w):
        for method, path in (
            ("GET", f"/workspaces/{w['ws']}"), ("PATCH", f"/workspaces/{w['ws']}"), ("DELETE", f"/workspaces/{w['ws']}"),
            ("GET", f"/workspaces/{w['ws']}/members"), ("POST", f"/workspaces/{w['ws']}/members"),
            ("DELETE", f"/workspaces/{w['ws']}/members/{user}"),
            ("GET", f"/workspaces/{w['ws']}/projects"), ("POST", f"/workspaces/{w['ws']}/projects"),
            ("GET", f"/projects/{w['project']}"), ("PATCH", f"/projects/{w['project']}"),
            ("DELETE", f"/projects/{w['project']}"),
            ("GET", f"/projects/{w['project']}/releases"), ("POST", f"/projects/{w['project']}/releases"),
            ("GET", f"/releases/{w['release']}"), ("PATCH", f"/releases/{w['release']}"),
            ("DELETE", f"/releases/{w['release']}"),
        ):
            await self.call(user, method, path, {"name": "x", "userId": user}, 404)
        for kind, record in w["records"].items():
            for method, path in (
                ("GET", f"/projects/{w['project']}/{kind}"), ("POST", f"/projects/{w['project']}/{kind}"),
                ("GET", f"/{kind}/{record}"), ("PATCH", f"/{kind}/{record}"), ("DELETE", f"/{kind}/{record}"),
            ):
                await self.call(user, method, path, {"versionId": w["release"]}, 404)
        for path in ("/run-test", "/scan"):
            await self.call(user, "POST", path, {"projectId": w["project"], "url": "https://example.com"}, 404)

    async def test_organizations_are_invisible_to_each_other(self):
        a, b = await self.organization("alice"), await self.organization("bob")
        await self.assert_workspace_hidden("bob", a)
        root = f"/organizations/{a['org']}"
        role = a["roles"]["QA Lead"]
        for method, path in (
            ("GET", root), ("PATCH", root), ("GET", f"{root}/roles"), ("POST", f"{root}/roles"),
            ("PATCH", f"{root}/roles/{role}"), ("DELETE", f"{root}/roles/{role}"),
            ("GET", f"{root}/members"), ("PATCH", f"{root}/members/alice"), ("DELETE", f"{root}/members/alice"),
            ("GET", f"{root}/invitations"), ("POST", f"{root}/invitations"), ("DELETE", f"{root}/invitations/x"),
            ("GET", f"{root}/workspaces"), ("POST", f"{root}/workspaces"),
        ):
            await self.call("bob", method, path, {"name": "x"}, 404)
        self.assertEqual([o["id"] for o in await self.call("bob", "GET", "/organizations")], [b["org"]])

        # Bob cannot pull another organization's objects into his own, either.
        mine = f"/organizations/{b['org']}"
        await self.call("bob", "PATCH", f"{mine}/roles/{role}", {"name": "x"}, 404)
        await self.call("bob", "PATCH", f"{mine}/members/bob", {"roleId": a["roles"]["Admin"]}, 404)
        await self.call("bob", "POST", f"/workspaces/{b['ws']}/members", {"userId": "alice"}, 404)
        invite = {"email": "z@example.com", "roleId": role}
        await self.call("bob", "POST", f"{mine}/invitations", invite, 404)
        invite = {"email": "z@example.com", "roleId": b["roles"]["Admin"], "workspaceIds": [a["ws"]]}
        await self.call("bob", "POST", f"{mine}/invitations", invite, 404)

    async def test_members_only_see_workspaces_they_were_added_to(self):
        org = await self.organization("alice")
        other = await self.workspace("alice", org["org"])
        await self.join("alice", org, "carol")
        listed = await self.call("carol", "GET", f"/organizations/{org['org']}/workspaces")
        self.assertEqual([w["id"] for w in listed], [org["ws"]])
        await self.call("carol", "GET", f"/releases/{org['release']}")
        await self.assert_workspace_hidden("carol", other)

        await self.call("alice", "POST", f"/workspaces/{other['ws']}/members", {"userId": "carol"}, 204)
        await self.call("carol", "GET", f"/projects/{other['project']}")
        await self.call("alice", "DELETE", f"/workspaces/{other['ws']}/members/carol", expect=204)
        await self.assert_workspace_hidden("carol", other)

        await self.call("alice", "DELETE", f"/organizations/{org['org']}/members/carol", expect=204)
        await self.assert_workspace_hidden("carol", org)
        await self.call("carol", "GET", f"/organizations/{org['org']}", expect=404)
        # Rejoining must not bring old workspace access back.
        await self.join("alice", org, "carol", workspaces=[])
        await self.assert_workspace_hidden("carol", org)

    async def test_only_admins_manage_the_organization(self):
        org = await self.organization("alice")
        await self.join("alice", org, "mike", "QA Manager")
        root = f"/organizations/{org['org']}"
        for method, path in (
            ("PATCH", root), ("GET", f"{root}/roles"), ("POST", f"{root}/roles"), ("GET", f"{root}/members"),
            ("PATCH", f"{root}/members/mike"), ("DELETE", f"{root}/members/alice"), ("POST", f"{root}/invitations"),
            ("POST", f"{root}/workspaces"), ("DELETE", f"/workspaces/{org['ws']}"),
            ("POST", f"/workspaces/{org['ws']}/members"), ("DELETE", f"/workspaces/{org['ws']}/members/mike"),
        ):
            await self.call("mike", method, path, {"name": "x", "roleId": org["roles"]["Admin"]}, 403)

    async def test_roles_are_enforced_and_belong_to_one_organization(self):
        a, b = await self.organization("alice"), await self.organization("bob")
        self.assertEqual(set(a["roles"]), {"Admin", "Project Manager", "QA Manager", "QA Lead", "QA Analyst"})
        roles = f"/organizations/{a['org']}/roles"
        custom = await self.call("alice", "POST", roles, {
            "name": "Stakeholder", "permissions": {"projects": "view", "releases": "read_write"}}, 201)
        a["roles"]["Stakeholder"] = custom["id"]
        await self.join("alice", a, "sam", "Stakeholder")
        await self.join("bob", b, "ann", "QA Analyst")

        await self.call("sam", "GET", f"/projects/{a['project']}")
        await self.call("sam", "PATCH", f"/projects/{a['project']}", {"name": "x"}, 403)
        await self.call("sam", "PATCH", f"/releases/{a['release']}", {"name": "R2"})
        await self.call("sam", "GET", f"/workspaces/{a['ws']}/members", expect=403)
        await self.call("sam", "POST", "/run-test", {"projectId": a["project"]}, 403)
        await self.call("alice", "PATCH", f"{roles}/{custom['id']}", {"permissions": {"releases": "none"}})
        await self.call("sam", "GET", f"/releases/{a['release']}", expect=403)

        # Alice restricting her QA Analysts leaves Bob's untouched.
        await self.call("alice", "PATCH", f"{roles}/{a['roles']['QA Analyst']}", {"permissions": {"projects": "none"}})
        await self.call("ann", "GET", f"/projects/{b['project']}")

        await self.call("alice", "DELETE", f"{roles}/{custom['id']}", expect=409)  # still in use
        await self.call("alice", "PATCH", f"{roles}/{a['roles']['Admin']}", {"name": "x"}, 400)
        for bad in ({"members": "read_write"}, {"projects": "all"}, {"other": "view"}, None):
            await self.call("alice", "POST", roles, {"name": "Bad", "permissions": bad}, 400)

    async def test_last_admin_is_protected(self):
        org = await self.organization("alice")
        me = f"/organizations/{org['org']}/members/alice"
        await self.call("alice", "DELETE", me, expect=409)
        await self.call("alice", "PATCH", me, {"roleId": org["roles"]["QA Lead"]}, 409)
        await self.join("alice", org, "dave", "Admin")
        await self.call("alice", "PATCH", me, {"roleId": org["roles"]["QA Lead"]})

    async def test_invitation_codes(self):
        org = await self.organization("alice")
        path = f"/organizations/{org['org']}/invitations"
        body = {"email": "Erin@Example.com", "roleId": org["roles"]["QA Lead"], "workspaceIds": [org["ws"]]}
        first = await self.call("alice", "POST", path, body, 201)
        second = await self.call("alice", "POST", path, body, 201)
        listed = await self.call("alice", "GET", path)
        self.assertEqual([i["id"] for i in listed], [second["id"]])
        self.assertNotIn("code", listed[0])

        async def accept(invitation, expect, user="erin"):
            await self.call(user, "POST", "/invitations/accept", {"code": invitation["code"]}, expect)

        await accept(first, 404)  # replaced
        await accept({"code": second["id"]}, 404)
        await self.call("alice", "DELETE", f"{path}/{second['id']}", expect=204)
        await accept(second, 404)  # revoked
        with patch("tenancy.routes.INVITATION_LIFETIME", timedelta(days=-1)):
            await accept(await self.call("alice", "POST", path, body, 201), 404)
        third = await self.call("alice", "POST", path, body, 201)
        await accept(third, 200)
        await accept(third, 404, "mallory")  # works once
        await self.call("erin", "GET", f"/projects/{org['project']}")
        await self.call("alice", "POST", path, body, 409)

    async def test_logins_are_checked_with_buildai(self):
        for token, expected in (("expired", 401), ("nobody", 401), ("outage", 503), ("two words", 401)):
            await self.call("", "GET", "/me", expect=expected, headers={"Authorization": f"Bearer {token}"})
        await self.call("", "GET", "/me", expect=401, headers={"X-API-Key": "whatever"})
        await self.call("alice", "GET", "/me")
        with patch("tenancy.identity.httpx.AsyncClient", side_effect=AssertionError("should be cached")):
            await self.call("alice", "GET", "/me")

    async def test_browser_can_run_tests_without_the_shared_secret(self):
        org = await self.organization("alice")
        body = {"projectId": org["project"], "testCase": {"testType": "api", "steps": []}}
        with patch("utils.auth.EXECUTOR_SECRET", "s"):
            await self.call("alice", "POST", "/run-test", body)
            # The old proxy (no user token), and the secret alone, get nothing.
            await self.call("", "POST", "/run-test", body, 401, headers={"X-API-Key": "s"})

    async def test_deleting_a_workspace_deletes_its_contents(self):
        org = await self.organization("alice")
        await self.call("alice", "DELETE", f"/workspaces/{org['ws']}", expect=204)
        await self.assert_workspace_hidden("alice", org)

    async def test_projects_and_releases_have_a_status(self):
        org = await self.organization("alice")
        for path, default in ((f"/projects/{org['project']}", "active"), (f"/releases/{org['release']}", "draft")):
            self.assertEqual((await self.call("alice", "GET", path))["status"], default)
            await self.call("alice", "PATCH", path, {"status": "archived"})
            await self.call("alice", "PATCH", path, {"name": "renamed"})
            self.assertEqual((await self.call("alice", "GET", path))["status"], "archived")
            for bad in ("deleted", None, ["active"]):
                await self.call("alice", "PATCH", path, {"status": bad}, 400)

    async def test_records(self):
        a, b = await self.organization("alice"), await self.organization("bob")
        path = f"/projects/{a['project']}/issues"
        issue = await self.call("alice", "POST", path, {
            "versionId": a["release"], "issueTitle": "Broken", "connectedTestCaseId": "t1",
            "id": "x", "projectId": b["project"], "createdBy": "bob", "history": [{"n": 1}]}, 201)
        self.assertEqual((issue["projectId"], issue["createdBy"], issue["history"]), (a["project"], "alice", [{"n": 1}]))
        found = await self.call("alice", "GET", f"{path}?versionId={a['release']}&connectedTestCaseId=t1")
        self.assertEqual([i["id"] for i in found], [issue["id"]])
        self.assertEqual(await self.call("alice", "GET", f"{path}?versionId={b['release']}"), [])

        changed = await self.call("alice", "PATCH", f"/issues/{issue['id']}", {"status": "closed", "versionId": b["release"]})
        self.assertEqual((changed["status"], changed["issueTitle"], changed["versionId"]), ("closed", "Broken", a["release"]))
        await self.call("alice", "GET", f"/test-cases/{issue['id']}", expect=404)  # wrong kind
        for version in (b["release"], None, "missing"):
            await self.call("alice", "POST", path, {"versionId": version}, 400)

        await self.call("alice", "DELETE", f"/releases/{a['release']}", expect=204)
        await self.call("alice", "GET", f"/issues/{issue['id']}", expect=404)

    async def test_record_permissions(self):
        org = await self.organization("alice")
        await self.join("alice", org, "ann", "QA Analyst")
        await self.join("alice", org, "pam", "Project Manager")
        records = org["records"]
        await self.call("ann", "GET", f"/knowledge-base/{records['knowledge-base']}")
        await self.call("ann", "DELETE", f"/knowledge-base/{records['knowledge-base']}", expect=403)
        await self.call("ann", "PATCH", f"/test-cases/{records['test-cases']}", {"status": "pass"})
        await self.call("pam", "PATCH", f"/test-runs/{records['test-runs']}", {"status": "x"}, 403)

    async def test_release_details_and_upgrade_from_first_version(self):
        async with db._engine.begin() as connection:
            for statement in ("DROP TABLE records", "DROP INDEX ux_releases_project_id_id",
                              "ALTER TABLE releases DROP COLUMN details"):
                await connection.execute(text(statement))
        await db.create_tables()
        await db.create_tables()
        org = await self.organization("alice")
        path = f"/releases/{org['release']}"
        await self.call("alice", "PATCH", path, {"uatDates": ["2027-01-01"], "status": "in_testing", "junk": 1})
        release = await self.call("alice", "PATCH", path, {"extractedUsers": ["Admin"]})
        self.assertEqual((release["uatDates"], release["extractedUsers"], release["status"]),
                         (["2027-01-01"], ["Admin"], "in_testing"))
        self.assertNotIn("junk", release)

    async def test_execution_is_tied_to_the_project(self):
        a, b = await self.organization("alice"), await self.organization("bob")
        run_id = "3F2504E0-4F89-11D3-9A0C-0305E82C3301"
        with patch("app.run_api_test", AsyncMock(return_value=("SUCCESS", ["ok"]))) as run:
            body = {"testCase": {"testType": "api", "steps": []}, "runId": run_id}
            await self.call("alice", "POST", "/run-test", body, 400)  # no projectId
            await self.call("alice", "POST", "/run-test", {**body, "projectId": a["project"]})
            self.assertTrue(run.call_args.args[0]["uploadRoot"].endswith(a["org"]))
            await self.call("alice", "POST", "/run-test", {**body, "projectId": a["project"]})
            for stolen in (run_id, run_id.lower(), run_id.replace("-", "")):
                await self.call("bob", "POST", "/run-test", {**body, "projectId": b["project"], "runId": stolen}, 404)
            for bad in (f"x/../{run_id}", f"{run_id}?a=1", {"a": 1}):
                await self.call("bob", "POST", "/run-test", {**body, "projectId": b["project"], "runId": bad}, 400)
            self.assertEqual(run.await_count, 2)

            with patch("app.EXTERNAL_API_KEY", "ci"):
                response = await self.client.post(
                    "/api/external/run", json={**body, "versionId": "v"}, headers={"X-API-KEY": "ci"})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(run.call_args.args[0]["runId"])


class SingleTenantTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_configuration_only_the_shared_secret_applies(self):
        client = executor.app.test_client()
        body = {"test_type": "api", "steps": []}
        with patch("utils.auth.EXECUTOR_SECRET", "s"):
            self.assertEqual((await client.post("/run-test", json=body)).status_code, 401)
            response = await client.post("/run-test", json=body, headers={"X-API-Key": "s"})
            self.assertEqual(response.status_code, 200)
        self.assertEqual((await client.get("/api/v1/me")).status_code, 503)

    def test_half_configuration_is_refused(self):
        for settings in (("sqlite://", ""), ("", APP), ("sqlite://", "a/b"), ("sqlite://", APP, "http://x")):
            with self.assertRaises(RuntimeError):
                db.configure(*settings)
        self.assertFalse(db.enabled())

    def test_hosted_postgres_urls_are_adapted(self):
        url = db._async_url("postgres://u:p@h/d?sslmode=require&channel_binding=require")
        self.assertEqual(url.render_as_string(False), "postgresql+asyncpg://u:p@h/d?ssl=require")


class GuardTests(unittest.TestCase):
    def test_only_web_urls_open(self):
        require_web_url("HTTPS://example.com")
        for url in ("file:///etc/passwd", "view-source:file:///etc/passwd", " file:///x", "", "chrome://version"):
            with self.assertRaises(ValueError):
                require_web_url(url)

    def test_uploads_stay_inside_the_organization_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            mine, theirs = Path(folder, "a"), Path(folder, "b")
            for path in (mine, theirs):
                path.mkdir()
                (path / "f.txt").write_text("x")
            (mine / "link").symlink_to(theirs / "f.txt")
            self.assertEqual(resolve_upload("f.txt", str(mine)), str((mine / "f.txt").resolve()))
            for path in ("../b/f.txt", str(theirs / "f.txt"), "link", "missing"):
                with self.assertRaises(ValueError):
                    resolve_upload(path, str(mine))


if __name__ == "__main__":
    unittest.main()
