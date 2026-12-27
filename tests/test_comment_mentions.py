"""Editing a comment emails only people newly @mentioned, judged against the stored text."""
from datetime import datetime

from app.tasks import TasksConfig

TS = datetime(2026, 12, 27, 10, 0, 0)


class Db:
    def __init__(self, content):
        self.doc = {"task_id": "7", "project_name": "alpha",
                    "comments": [{"author": "ann@x.com", "content": content, "timestamp": TS}]}

    async def find_document(self, collection, query):
        return self.doc

    async def update_one_document(self, collection, query, update):
        self.doc["comments"] = update["$set"]["comments"]
        return {"modified_count": 1}


async def test_edit_reports_the_stored_text_before_the_change():
    db = Db("hi @bob@x.com")
    previous = {}
    ok, _ = await TasksConfig(db, None).edit_comment("alpha", "7", TS.isoformat(), "hi @bob@x.com @cat@x.com",
                                                     "ann@x.com", previous=previous)
    assert ok and previous["content"] == "hi @bob@x.com"
    assert db.doc["comments"][0]["content"].endswith("@cat@x.com")


async def test_only_the_author_can_edit_and_nothing_is_reported_otherwise():
    previous = {}
    ok, msg = await TasksConfig(Db("hi"), None).edit_comment("alpha", "7", TS.isoformat(), "changed",
                                                             "eve@x.com", previous=previous)
    assert not ok and "own comments" in msg and previous == {}


async def test_route_emails_only_new_mentions_even_without_original_content(monkeypatch):
    import app.routes.tasks as routes
    from app.models import Models
    CommentUpdate = Models.CommentUpdate

    db = Db("hi @bob@x.com")
    monkeypatch.setattr(routes, "tasks_config", TasksConfig(db, None))

    async def current_user(token):
        return {"username": "ann@x.com"}
    monkeypatch.setattr(routes.authenticator, "get_current_user", current_user)

    class Tasks:
        def __init__(self):
            self.calls = []

        def add_task(self, fn, *args):
            self.calls.append(args)

    bg = Tasks()
    body = CommentUpdate(comment_timestamp=TS.isoformat(), content="hi @bob@x.com @cat@x.com")
    await routes.edit_comment.__wrapped__("alpha", "7", body, bg, session_token="t", user={"username": "ann@x.com"})
    assert [c[-1] for c in bg.calls] == [["cat@x.com"]]

    bg2 = Tasks()  # saving again with the same text sends nothing
    await routes.edit_comment.__wrapped__("alpha", "7", body, bg2, session_token="t", user={"username": "ann@x.com"})
    assert bg2.calls == []
