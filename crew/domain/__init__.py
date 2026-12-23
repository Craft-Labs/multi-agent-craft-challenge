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
