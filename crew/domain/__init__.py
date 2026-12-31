"""Domain pack for the demo feature: a reading list (save / dedupe / order / remove / UI / push)."""

# Business topics PM agents may use. The PM speaks only in these - never in layers.
TOPICS = ["add", "dedupe", "order", "remove", "ui", "realtime", "ux_feel"]

TOPIC_TEXT = {
    "add": "A logged-in user can save an article (URL plus optional title) to their reading list.",
    "dedupe": "Saving the same URL twice never creates a duplicate entry.",
    "order": "The reading list is shown newest first.",
    "remove": "A user can remove an item from their list, and only their own items.",
    "ui": "The page shows the list with a save form and a remove button on every item.",
    "realtime": "Changes to the list appear instantly on all of the user's open devices without a refresh.",
    "ux_feel": "Saving articles for later feels effortless and delightful.",
}
UNTESTABLE = {"ux_feel"}

# Tech-Lead knowledge: which layers a business topic touches.
TOPIC_LAYERS = {
    "add": ["db", "be", "fe"], "dedupe": ["db", "be"], "order": ["be"],
    "remove": ["be", "fe"], "ui": ["fe"], "realtime": ["be"],
}
ROLE_TITLES = {"db": "Database schema", "be": "Backend API", "fe": "Frontend page"}
ROLE_KEYS = {"db": "db-schema", "be": "be-api", "fe": "fe-ui"}
ROLES = ("db", "be", "fe")


def platform_contract(story_version: int, topics) -> dict:
    """The interface QA verifies: file paths, entrypoint signature, routes, DOM hooks.

    It is a property of the platform, not of whatever the Tech Lead writes, so code overlays it on
    every plan. A model's own contract text can add detail but cannot drop or change these fields.
    """
    from . import templates as T
    routes = [{"method": "POST", "path": "/api/reading-list", "body": {"url": "string", "title": "string?"},
               "responses": {"201": "created item", "200": "existing item (duplicate URL)", "400": "invalid URL"}},
              {"method": "GET", "path": "/api/reading-list", "responses": {"200": {"items": "newest first"}}},
              {"method": "DELETE", "path": "/api/reading-list/{id}", "responses": {"204": "removed", "404": "not found / not yours"}}]
    contract = {
        "story_version": story_version,
        "table": {"name": "reading_list_items", "columns": ["id", "user_id", "url", "title", "saved_at"],
                  "unique": ["user_id", "url"],
                  "rules": ["every column is NOT NULL; id is autoincrement; saved_at is set by the backend (ISO-8601 UTC)",
                            "title is optional in a request: when it is omitted or empty, store the url as the title"]},
        "backend": {"file": T.BE_PATH, "entrypoint": "handle_request(conn, method, path, user_id, body=None) -> (status, payload)",
                    "connection": "conn is a sqlite3.Connection (Python stdlib). Use conn.execute(sql, params) with '?' placeholders "
                                  "and conn.commit(); no ORM, no cursor context managers, no '%s' placeholders.",
                    "routes": routes, "item": {"id": "int", "url": "str", "title": "str", "saved_at": "iso8601"}},
        "frontend": {"file": T.FE_PATH, "hooks": {"form": "#add-form", "list": "#reading-list", "remove_button": ".remove-btn"}},
        "database": {"file": T.DB_PATH},
    }
    if "realtime" in topics:
        contract["backend"]["push"] = "subscribe(user_id) -> queue.Queue of {'type': 'added'|'removed', ...}"
    return contract
