"""In-memory stand-in for the parts of the GitHub REST API the macro and auto-mod use."""

import base64
import hashlib
import json as jsonlib
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse

REPO = "noahp0582/tds-community-strats"


class Response:
    def __init__(self, status, body=None, content=b""):
        self.status_code = status
        self._body = body
        self.content = content if body is None else jsonlib.dumps(body).encode()
        self.text = self.content.decode(errors="replace")

    def json(self):
        return self._body


class FakeGitHub:
    def __init__(self, push=True, users_age=None):
        self.files = {}          # path -> bytes on main
        self.issues = []         # dicts: number, title, labels, state, comments[], user
        self.pulls = []          # dicts: number, title, user, head sha, files{name: bytes}, state, checks
        self.push = push
        self.blocks = set()
        self.calls = []
        self.users_age = users_age or {}
        self.remote_words = None  # LDNOOBW list text, None = download fails
        self.next_id = 1
        self.authors = {}         # folder -> commit author logins (None = unknown email)

    # helpers for tests
    def add_issue(self, title, labels=("strat",), user="alice"):
        issue = {"number": self.next_id, "title": title, "labels": [{"name": n} for n in labels], "state": "open",
                 "comments": [], "user": {"login": user}, "updated_at": f"2026-01-0{self.next_id % 9 + 1}"}
        self.next_id += 1
        self.issues.append(issue)
        return issue

    def add_comment(self, issue, user, body):
        comment = {"id": self.next_id, "user": {"login": user}, "body": body, "created_at": "2026-01-01T00:00:00Z"}
        self.next_id += 1
        issue["comments"].append(comment)
        return comment

    def sha(self, data):
        return hashlib.sha1(data).hexdigest()

    def _issue(self, number):
        for issue in self.issues:
            if issue["number"] == int(number):
                return issue
        pull = next(p for p in self.pulls if p["number"] == int(number))  # pull requests are issues too
        pull.setdefault("comments", [])
        pull.setdefault("labels", [])
        return pull

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        self.calls.append((method, url, json))
        parsed = urlparse(url)
        path = unquote(parsed.path)
        if "LDNOOBW" in url:
            if self.remote_words is None:
                return Response(503, content=b"unavailable")
            return Response(200, content=self.remote_words.encode())
        if parsed.netloc == "raw.githubusercontent.com":
            file_path = path.split("/main/", 1)[1]
            if file_path in self.files:
                return Response(200, content=self.files[file_path])
            return Response(404, content=b"not found")
        for pull in self.pulls:
            for name, data in pull["files"].items():
                if url == f"https://raw.pull/{pull['number']}/{name}":
                    return Response(200, content=data)
        if path.startswith("/user/blocks/"):
            login = path.rsplit("/", 1)[1]
            (self.blocks.add if method == "PUT" else self.blocks.discard)(login)
            return Response(204, content=b"")
        if path.startswith("/users/"):
            return Response(200, {"login": path.rsplit("/", 1)[1],
                                  "created_at": self.users_age.get(path.rsplit("/", 1)[1], "2020-01-01T00:00:00Z")})
        prefix = f"/repos/{REPO}"
        assert path.startswith(prefix), url
        rest = path[len(prefix):]
        params = params or {}

        if rest == "" and method == "GET":
            return Response(200, {"default_branch": "main", "permissions": {"push": self.push}})
        if rest == "/git/trees/main":
            return Response(200, {"tree": [{"path": p, "type": "blob", "sha": self.sha(d)} for p, d in self.files.items()]})
        if rest.startswith("/contents/"):
            file_path = rest[len("/contents/"):]
            if method == "GET":
                if file_path not in self.files:
                    return Response(404, {"message": "Not Found"})
                data = self.files[file_path]
                return Response(200, {"content": base64.b64encode(data).decode(), "sha": self.sha(data)})
            if method == "PUT":
                if not self.push:
                    return Response(403, {"message": "no push"})
                if file_path in self.files and json.get("sha") != self.sha(self.files[file_path]):
                    return Response(409, {"message": "sha mismatch"})
                self.files[file_path] = base64.b64decode(json["content"])
                return Response(201, {"content": {"path": file_path}})
            if method == "DELETE":
                self.files.pop(file_path)
                return Response(200, {})
        if rest == "/issues" and method == "GET":
            wanted = set(params.get("labels", "").split(",")) - {""}
            state = params.get("state", "open")
            found = [i for i in self.issues if wanted <= {l["name"] for l in i["labels"]}
                     and (state == "all" or i["state"] == state)]
            page = int(params.get("page", 1))
            return Response(200, found[(page - 1) * 100: page * 100])
        if rest == "/issues" and method == "POST":
            issue = self.add_issue(json["title"], json.get("labels", []), user="me")
            return Response(201, issue)
        parts = rest.strip("/").split("/")
        if parts[0] == "issues" and parts[1] == "comments" and method == "DELETE":
            for issue in self.issues:
                issue["comments"] = [c for c in issue["comments"] if c["id"] != int(parts[2])]
            return Response(204, content=b"")
        if parts[0] == "issues" and len(parts) >= 2:
            issue = self._issue(parts[1])
            if len(parts) == 2 and method == "PATCH":
                issue.update(json)
                return Response(200, issue)
            if parts[2] == "comments":
                if method == "GET":
                    return Response(200, issue["comments"])
                return Response(201, self.add_comment(issue, "me", json["body"]))
            if parts[2] == "labels":
                if method == "POST":
                    issue["labels"] += [{"name": n} for n in json["labels"]]
                    return Response(200, issue["labels"])
                if method == "DELETE":
                    issue["labels"] = [l for l in issue["labels"] if l["name"] != parts[3]]
                    return Response(200, issue["labels"])
            if parts[2] == "lock":
                issue["locked"] = True
                return Response(204, content=b"")
        if parts[0] == "pulls":
            def summary(p):
                return {"number": p["number"], "title": p["title"], "user": {"login": p["user"]},
                        "head": {"sha": p["sha"]}, "state": p["state"],
                        "created_at": p.get("created_at", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))}

            if len(parts) == 1:
                state = params.get("state", "open")
                return Response(200, [summary(p) for p in self.pulls if state == "all" or p["state"] == state])
            pull = next(p for p in self.pulls if p["number"] == int(parts[1]))
            if len(parts) == 2 and method == "PATCH":
                pull.update(json)
                return Response(200, {})
            if len(parts) == 2:
                return Response(200, summary(pull))
            if parts[2] == "files":
                return Response(200, [{"filename": n, "status": "added", "raw_url": f"https://raw.pull/{pull['number']}/{n}"}
                                      for n in pull["files"]])
            if parts[2] == "merge":
                pull["state"] = "merged"
                self.files.update(pull["files"])
                return Response(200, {"merged": True})
        if rest == "/commits":
            return Response(200, [{"author": {"login": login} if login else None}
                                  for login in self.authors.get(params["path"], [])])
        if parts[0] == "commits" and parts[2] == "check-runs":
            pull = next(p for p in self.pulls if p["sha"] == parts[1])
            return Response(200, {"check_runs": [{"name": "scan", "conclusion": pull.get("ci", "success")}]})
        raise AssertionError(f"unhandled {method} {url}")
