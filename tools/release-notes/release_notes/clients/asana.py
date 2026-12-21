"""Asana API: tasks, sections, tags, comments."""

from __future__ import annotations

from collections.abc import Iterable

import requests

from ..clients.http import TIMEOUT, ApiSession
from ..errors import ReleaseNotesError
from ..models import AsanaTask, Candidate

ASANA_API = "https://app.asana.com/api/1.0"


class Asana:
    """The few Asana REST calls the tools need."""

    def __init__(self, token: str, session: requests.Session | None = None):
        self.s = session or ApiSession("Asana")
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})
        self._sections: dict[tuple[str, str], str | None] = {}

    def _get_all(self, path: str, params: dict) -> list[dict]:
        """GET a list endpoint, following Asana's pagination."""
        params = {**params, "limit": 100}
        out: list[dict] = []
        while True:
            r = self.s.get(f"{ASANA_API}{path}", params=params, timeout=TIMEOUT)
            self._check(r, path)
            body = r.json()
            out.extend(body.get("data", []))
            nxt = body.get("next_page")
            if not nxt:
                return out
            params["offset"] = nxt["offset"]

    @staticmethod
    def _check(r: requests.Response, what: str) -> None:
        if r.status_code >= 400:
            try:
                msg = "; ".join(e.get("message", "") for e in r.json().get("errors", []))
            except ValueError:
                msg = r.text[:200]
            raise ReleaseNotesError(f"Asana error {r.status_code} on {what}: {msg}")

    TASK_FIELDS = "name,permalink_url,tags.name,projects.name,workspace"

    def task(self, gid: str) -> AsanaTask | None:
        """Return the task, or None when it does not exist or the token cannot see it."""
        r = self.s.get(
            f"{ASANA_API}/tasks/{gid}", params={"opt_fields": self.TASK_FIELDS}, timeout=TIMEOUT
        )
        if r.status_code in (403, 404):
            return None
        self._check(r, f"task {gid}")
        return self._task(r.json()["data"])

    def section_tasks(self, section_gid: str) -> list[AsanaTask]:
        """The tasks in a section, in Asana's order."""
        data = self._get_all(f"/sections/{section_gid}/tasks", {"opt_fields": self.TASK_FIELDS})
        return [self._task(d) for d in data]

    @staticmethod
    def _task(d: dict) -> AsanaTask:
        return AsanaTask(
            gid=d["gid"],
            name=d.get("name") or "",
            url=d.get("permalink_url") or f"https://app.asana.com/0/0/{d['gid']}",
            tags=tuple(t.get("name", "") for t in d.get("tags", [])),
            projects=tuple((p["gid"], p.get("name", "")) for p in d.get("projects", [])),
            workspace=(d.get("workspace") or {}).get("gid", ""),
        )

    def section(self, project_gid: str, name: str) -> str | None:
        """Return the gid of the project's section with this name (any case), or None."""
        key = (project_gid, name.strip().lower())
        if key not in self._sections:
            sections = self._get_all(f"/projects/{project_gid}/sections", {"opt_fields": "name"})
            self._sections[key] = next(
                (s["gid"] for s in sections if s["name"].strip().lower() == key[1]), None
            )
        return self._sections[key]

    def move_to_section(self, task_gid: str, section_gid: str) -> None:
        r = self.s.post(
            f"{ASANA_API}/sections/{section_gid}/addTask",
            json={"data": {"task": task_gid}},
            timeout=TIMEOUT,
        )
        self._check(r, f"moving task {task_gid}")

    def tag_gid(self, workspace_gid: str, name: str) -> str:
        """Return the workspace's tag with this name, creating it if needed."""
        for t in self._get_all("/tags", {"workspace": workspace_gid, "opt_fields": "name"}):
            if t["name"] == name:
                return t["gid"]
        r = self.s.post(
            f"{ASANA_API}/tags",
            json={"data": {"name": name, "workspace": workspace_gid}},
            timeout=TIMEOUT,
        )
        self._check(r, "create tag")
        return r.json()["data"]["gid"]

    def add_tag(self, task_gid: str, tag_gid: str) -> None:
        r = self.s.post(
            f"{ASANA_API}/tasks/{task_gid}/addTag",
            json={"data": {"tag": tag_gid}},
            timeout=TIMEOUT,
        )
        self._check(r, f"tagging task {task_gid}")

    def remove_tag(self, task_gid: str, tag_gid: str) -> None:
        r = self.s.post(
            f"{ASANA_API}/tasks/{task_gid}/removeTag",
            json={"data": {"tag": tag_gid}},
            timeout=TIMEOUT,
        )
        self._check(r, f"untagging task {task_gid}")

    def open_tasks(self, project_gid: str, completed_since: str) -> list[Candidate]:
        """The project's tasks that are open, or were completed after `completed_since`,
        with their section in this project and their description."""
        data = self._get_all(
            f"/projects/{project_gid}/tasks",
            {
                "opt_fields": self.TASK_FIELDS
                + ",notes,memberships.project.gid,memberships.section.name",
                "completed_since": completed_since,
            },
        )
        out = []
        for d in data:
            section = next(
                (
                    (m.get("section") or {}).get("name", "")
                    for m in d.get("memberships", [])
                    if (m.get("project") or {}).get("gid") == project_gid
                ),
                "",
            )
            out.append(Candidate(self._task(d), section, d.get("notes") or ""))
        return out

    def task_comments(self, task_gid: str) -> list[str]:
        """The text of the task's comments, oldest first."""
        stories = self._get_all(f"/tasks/{task_gid}/stories", {"opt_fields": "type,text"})
        return [d.get("text") or "" for d in stories if d.get("type") == "comment"]

    def comment(self, task_gid: str, text: str) -> None:
        r = self.s.post(
            f"{ASANA_API}/tasks/{task_gid}/stories",
            json={"data": {"text": text}},
            timeout=TIMEOUT,
        )
        self._check(r, f"commenting on task {task_gid}")


def fetch_tasks(asana: Asana, task_ids: Iterable[str]) -> tuple[list[AsanaTask], list[str]]:
    """Fetch tasks by ID; return the found tasks and the IDs that could not be read."""
    tasks, missing = [], []
    for gid in dict.fromkeys(task_ids):
        task = asana.task(gid)
        if task is None:
            missing.append(gid)
        else:
            tasks.append(task)
    return tasks, missing
