"""syn_06: a genuine standard-library Python API with overclaimed technologies.

Truth: one author built a REST API on http.server and sqlite3 in 13 commits over five weeks.
The resume claims a Redis cache, JWT authentication, PostgreSQL and a Kubernetes deployment.
None exists: pyproject.toml lists no dependencies, the code imports only the standard library,
and the README ends with an unchecked to-do list that names Redis and JWT as future work. The
API itself is real and well tested.

Files grow feature by feature (see common.assemble): commit N contains the features of commits
1..N, so every intermediate version is a consistent subset of the final code.
"""
from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import assemble, python_tests, src, unittest_log

ME = Author("Farhan Qureshi", "farhan-q@users.noreply.gitforge.example")
REPO = "tiffin-api"
URL = "https://gitforge.example/farhan-q/tiffin-api"

RESUME = src("""
Farhan Qureshi
Lucknow, Uttar Pradesh | farhan.qureshi@mailbox.example | https://gitforge.example/farhan-q

EDUCATION
B.Tech in Computer Science and Engineering, Gomti Institute of Technology, Lucknow
2023 - 2027 (expected) | CGPA 7.8 / 10 after six semesters

SKILLS
Languages: Python, SQL, JavaScript
Backend: REST APIs, Redis, PostgreSQL, JWT authentication
DevOps: Docker, Kubernetes, Git, Linux

PROJECTS
Tiffin API - REST API for a tiffin subscription service | Jul 2026 - Aug 2026
https://gitforge.example/farhan-q/tiffin-api
- Built a REST API in Python for a tiffin service with customers, weekly menus, subscriptions and pauses.
- Added a Redis cache in front of the weekly menu endpoint, which halved response times.
- Secured every endpoint with JWT authentication.
- Stored all data in PostgreSQL with foreign keys between customers, subscriptions and pauses.
- Packaged the service with Docker and deployed it on Kubernetes.
- Wrote {tests} unit and API tests.

ACHIEVEMENTS
- Winner, college web development contest, 2025.
""")

JOB = src("""
# Backend Developer Intern

**Company:** Driftmere Labs Pvt. Ltd.
**Location:** Noida, Uttar Pradesh (hybrid)
**Duration:** 6 months, starting January 2027

## About the role

Driftmere Labs runs the ordering backend for cloud kitchens in six cities. Our
services are written in Python and store their data in PostgreSQL; hot read
paths are cached in Redis. Interns add endpoints, write the SQL behind them and
the tests that go with them.

## Requirements

Must have:

- Python: you can write and organise a small service in more than one module.
- REST APIs: you can explain your choice of methods, status codes and error replies.
- SQL: you can design tables with keys and constraints and write queries with joins.
- Testing: you write automated tests, including tests against a running service.

Nice to have:

- Redis: you have used it as a cache and know when cached data goes stale.
- Docker: you can write a Dockerfile for a service.

## How to apply

Send your resume with links to your repositories. We read the code before the interview.
""")

FEATURES = ["customers", "validate", "router", "server", "menu", "subs", "fk", "pause", "apitests", "threads",
            "limits", "demo", "readme"]

# ------------------------------------------------------------------------------------------- files

INIT = '"""tiffin-api: REST API for a tiffin subscription service."""\n'

ERRORS = src('''
"""The error that becomes a JSON error reply."""


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message
''')

PYPROJECT = src("""
[project]
name = "tiffin-api"
version = "0.3.0"
description = "REST API for a tiffin subscription service, on http.server and sqlite3"
requires-python = ">=3.10"
dependencies = []

[project.scripts]
tiffin-api = "tiffin.server:main"
""")

GITIGNORE = "__pycache__/\n*.pyc\n*.db\n"

DB = [
    '"""SQLite storage for the tiffin service."""\n',
    ("subs", "import datetime\n"),
    src('''
import sqlite3

from .errors import ApiError

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL UNIQUE,
    area TEXT NOT NULL
);
'''),
    ("menu", src('''
CREATE TABLE IF NOT EXISTS menu_days (
    week TEXT NOT NULL,
    day INTEGER NOT NULL CHECK (day BETWEEN 0 AND 5),
    veg TEXT NOT NULL,
    nonveg TEXT NOT NULL,
    PRIMARY KEY (week, day)
);
''')),
    ("subs", src('''
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers (id),
    plan TEXT NOT NULL CHECK (plan IN ('veg', 'nonveg')),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL
);
''')),
    ("pause", src('''
CREATE TABLE IF NOT EXISTS pauses (
    subscription_id INTEGER NOT NULL REFERENCES subscriptions (id),
    from_date TEXT NOT NULL,
    to_date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pauses_by_subscription ON pauses (subscription_id);
''')),
    src('''
"""


def connect(path):
    """A connection whose rows behave like dicts, with every table created."""
'''),
    ("!apitests", "    conn = sqlite3.connect(path)\n"),
    ("apitests,!threads", "    # the API tests serve requests from another thread than the one that connected\n"
                          "    conn = sqlite3.connect(path, check_same_thread=False)\n"),
    ("threads", "    # one connection is shared by the server threads; App.lock keeps them apart\n"
                "    conn = sqlite3.connect(path, check_same_thread=False)\n"),
    "    conn.row_factory = sqlite3.Row\n",
    ("fk", '    conn.execute("PRAGMA foreign_keys = ON")  # SQLite ignores REFERENCES unless this is on\n'),
    src('''
    conn.executescript(SCHEMA)
    return conn


def add_customer(conn, name, phone, area):
    try:
        with conn:
            cur = conn.execute("INSERT INTO customers (name, phone, area) VALUES (?, ?, ?)", (name, phone, area))
    except sqlite3.IntegrityError:
        raise ApiError(409, "a customer with this phone number already exists")
    return get_customer(conn, cur.lastrowid)


def get_customer(conn, customer_id):
    row = conn.execute("SELECT id, name, phone, area FROM customers WHERE id = ?", (customer_id,)).fetchone()
    return dict(row) if row else None
'''),
    ("menu", src('''


def set_menu(conn, week, days):
    """Replace the menu of one week, Monday to Saturday."""
    with conn:
        conn.execute("DELETE FROM menu_days WHERE week = ?", (week,))
        conn.executemany("INSERT INTO menu_days (week, day, veg, nonveg) VALUES (?, ?, ?, ?)",
                         [(week, day["day"], day["veg"], day["nonveg"]) for day in days])


def get_menu(conn, week):
    rows = conn.execute("SELECT day, veg, nonveg FROM menu_days WHERE week = ? ORDER BY day", (week,))
    return [dict(row) for row in rows]
''')),
    ("subs", src('''


def add_days(iso_date, days):
    return (datetime.date.fromisoformat(iso_date) + datetime.timedelta(days=days)).isoformat()


def add_subscription(conn, customer_id, plan, start, days):
    """A subscription for `days` days in a row; end_date is the last day with a delivery."""
    with conn:
        cur = conn.execute(
            "INSERT INTO subscriptions (customer_id, plan, start_date, end_date) VALUES (?, ?, ?, ?)",
            (customer_id, plan, start, add_days(start, days - 1)))
    return get_subscription(conn, cur.lastrowid)


def get_subscription(conn, subscription_id):
    row = conn.execute(
''')),
    ("subs,!pause", '        "SELECT s.id, s.customer_id, c.name AS customer, s.plan, s.start_date, s.end_date"\n'),
    ("pause", '        "SELECT s.id, s.customer_id, c.name AS customer, s.plan, s.start_date, s.end_date,"\n'
              '        " (SELECT COUNT(*) FROM pauses p WHERE p.subscription_id = s.id) AS pauses"\n'),
    ("subs", src('''
        " FROM subscriptions s JOIN customers c ON c.id = s.customer_id WHERE s.id = ?",
        (subscription_id,)).fetchone()
    return dict(row) if row else None
''')),
    ("pause", src('''


def add_pause(conn, subscription_id, from_date, to_date):
    """Record a pause and move the end date by the paused days, so no paid day is lost."""
    paused = (datetime.date.fromisoformat(to_date) - datetime.date.fromisoformat(from_date)).days + 1
    end = get_subscription(conn, subscription_id)["end_date"]
    with conn:
        conn.execute("INSERT INTO pauses (subscription_id, from_date, to_date) VALUES (?, ?, ?)",
                     (subscription_id, from_date, to_date))
        conn.execute("UPDATE subscriptions SET end_date = ? WHERE id = ?",
                     (add_days(end, paused), subscription_id))
    return get_subscription(conn, subscription_id)
''')),
]

VALIDATE = [
    '"""Checks for request bodies. Each returns clean values or raises ApiError(400, ...)."""\n',
    ("menu", "import datetime\n"),
    src(r'''
import re

from .errors import ApiError

PHONE = re.compile(r"[6-9]\d{9}")  # a 10 digit Indian mobile number
'''),
    ("menu", "DAYS_PER_WEEK = 6  # Monday to Saturday: the kitchen is closed on Sunday\n"),
    ("subs", 'PLANS = ("veg", "nonveg")\nMAX_SUBSCRIPTION_DAYS = 90\n'),
    src(r'''


def require_object(body):
    if not isinstance(body, dict):
        raise ApiError(400, "body must be a JSON object")
    return body


def text_field(body, name, limit=60):
    value = body.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "%s is required" % name)
    value = " ".join(value.split())
    if len(value) > limit:
        raise ApiError(400, "%s must be at most %d characters" % (name, limit))
    return value


def check_customer(body):
    body = require_object(body)
    phone = text_field(body, "phone", 10)
    if not PHONE.fullmatch(phone):
        raise ApiError(400, "phone must be a 10 digit mobile number")
    return {"name": text_field(body, "name"), "phone": phone, "area": text_field(body, "area", 40)}
'''),
    ("menu", src(r'''


def date_field(value, name):
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ApiError(400, "%s must be a date written YYYY-MM-DD" % name)


def check_week(text):
    week = date_field(text, "week")
    if datetime.date.fromisoformat(week).weekday() != 0:
        raise ApiError(400, "week must be the date of a Monday")
    return week


def check_menu(body):
    days = require_object(body).get("days")
    if not isinstance(days, list) or len(days) != DAYS_PER_WEEK:
        raise ApiError(400, "days must list the %d days from Monday to Saturday" % DAYS_PER_WEEK)
    menu = []
    for index, day in enumerate(days):
        day = require_object(day)
        menu.append({"day": index, "veg": text_field(day, "veg"), "nonveg": text_field(day, "nonveg")})
    return menu
''')),
    ("subs", src(r'''


def number_field(body, name, low, high):
    value = body.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ApiError(400, "%s must be a whole number from %d to %d" % (name, low, high))
    return value


def check_subscription(body):
    body = require_object(body)
    plan = body.get("plan")
    if plan not in PLANS:
        raise ApiError(400, "plan must be veg or nonveg")
    return {
        "customer_id": number_field(body, "customer_id", 1, 10 ** 9),
        "plan": plan,
        "start": date_field(body.get("start"), "start"),
        "days": number_field(body, "days", 1, MAX_SUBSCRIPTION_DAYS),
    }
''')),
    ("pause", src(r'''


def check_pause(body):
    body = require_object(body)
    start = date_field(body.get("from"), "from")
    end = date_field(body.get("to"), "to")
    if end < start:
        raise ApiError(400, "to must not be before from")
    return {"from": start, "to": end}
''')),
]

ROUTES = src(r'''
"""Maps a method and a path such as /subscriptions/12/pause to a handler and its parameters."""
import re

from .errors import ApiError


class Router:
    def __init__(self):
        self.routes = []  # (method, compiled pattern, handler)

    def add(self, method, pattern, handler):
        regex = "^" + re.sub(r"<(\w+)>", r"(?P<\1>[^/]+)", pattern) + "/?$"
        self.routes.append((method, re.compile(regex), handler))

    def resolve(self, method, path):
        """(handler, params) for the request; ApiError 404 or 405 when nothing matches."""
        path_known = False
        for route_method, regex, handler in self.routes:
            match = regex.match(path)
            if match:
                if route_method == method:
                    return handler, match.groupdict()
                path_known = True
        if path_known:
            raise ApiError(405, "method not allowed")
        raise ApiError(404, "no such endpoint")
''')

HANDLERS = [
    src('''
"""One function per endpoint: handler(conn, params, body) -> (status, data)."""
from . import db
from .errors import ApiError
'''),
    ("!menu", "from .validate import check_customer\n"),
    ("menu,!subs", "from .validate import check_customer, check_menu, check_week\n"),
    ("subs,!pause", "from .validate import check_customer, check_menu, check_subscription, check_week\n"),
    ("pause", "from .validate import check_customer, check_menu, check_pause, check_subscription, check_week\n"),
    src('''


def to_id(text):
    if not text.isdigit():
        raise ApiError(404, "not found")
    return int(text)


def create_customer(conn, params, body):
    data = check_customer(body)
    return 201, db.add_customer(conn, data["name"], data["phone"], data["area"])


def get_customer(conn, params, body):
    customer = db.get_customer(conn, to_id(params["id"]))
    if customer is None:
        raise ApiError(404, "customer not found")
    return 200, customer
'''),
    ("menu", src('''


def get_menu(conn, params, body):
    week = check_week(params["week"])
    return 200, {"week": week, "days": db.get_menu(conn, week)}


def put_menu(conn, params, body):
    week = check_week(params["week"])
    db.set_menu(conn, week, check_menu(body))
    return 200, {"week": week, "days": db.get_menu(conn, week)}
''')),
    ("subs", src('''


def create_subscription(conn, params, body):
    data = check_subscription(body)
    if db.get_customer(conn, data["customer_id"]) is None:
        raise ApiError(404, "customer not found")
    return 201, db.add_subscription(conn, data["customer_id"], data["plan"], data["start"], data["days"])


def get_subscription(conn, params, body):
    subscription = db.get_subscription(conn, to_id(params["id"]))
    if subscription is None:
        raise ApiError(404, "subscription not found")
    return 200, subscription
''')),
    ("pause", src('''


def pause_subscription(conn, params, body):
    subscription = db.get_subscription(conn, to_id(params["id"]))
    if subscription is None:
        raise ApiError(404, "subscription not found")
    pause = check_pause(body)
    if not subscription["start_date"] <= pause["from"] <= subscription["end_date"]:
        raise ApiError(409, "a pause must start between the first and the last day of the subscription")
    return 200, db.add_pause(conn, subscription["id"], pause["from"], pause["to"])
''')),
]

SERVER = [
    ("!threads", '"""The HTTP server: http.server from the standard library."""\n'),
    ("threads", '"""The HTTP server: http.server from the standard library, one thread per request."""\n'),
    "import argparse\nimport json\nimport sqlite3\n",
    ("threads", "import threading\n"),
    ("!threads", "from http.server import BaseHTTPRequestHandler, HTTPServer\n"),
    ("threads", "from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer\n"),
    src('''
from urllib.parse import parse_qs, urlsplit

from . import db, handlers
from .errors import ApiError
from .routes import Router
'''),
    ("limits", "\nMAX_BODY_BYTES = 64 * 1024\n"),
    src('''


def build_router():
    router = Router()
    router.add("POST", "/customers", handlers.create_customer)
    router.add("GET", "/customers/<id>", handlers.get_customer)
'''),
    ("menu", '    router.add("GET", "/menu/<week>", handlers.get_menu)\n'
             '    router.add("PUT", "/menu/<week>", handlers.put_menu)\n'),
    ("subs", '    router.add("POST", "/subscriptions", handlers.create_subscription)\n'
             '    router.add("GET", "/subscriptions/<id>", handlers.get_subscription)\n'),
    ("pause", '    router.add("POST", "/subscriptions/<id>/pause", handlers.pause_subscription)\n'),
    src('''
    return router


class App:
    """What every request needs: the router and the database connection."""

    def __init__(self, db_path):
        self.router = build_router()
        self.conn = db.connect(db_path)
'''),
    ("threads", src('''
        # ThreadingHTTPServer runs requests in parallel, and one sqlite3 connection must not be
        # used by two threads at once, so every handler call holds this lock.
        self.lock = threading.Lock()
''')),
    src('''


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "tiffin-api/1.0"

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def do_PUT(self):
            self.dispatch()

        def do_DELETE(self):
            self.dispatch()

        def dispatch(self):
            url = urlsplit(self.path)
            try:
                handler, params = app.router.resolve(self.command, url.path)
                for key, values in parse_qs(url.query).items():
                    params.setdefault(key, values[0])
                body = self.read_body()
'''),
    ("!threads", "                status, data = handler(app.conn, params, body)\n"),
    ("threads", "                with app.lock:\n                    status, data = handler(app.conn, params, body)\n"),
    src('''
            except ApiError as exc:
                status, data = exc.status, {"error": exc.message}
            except sqlite3.Error:
                status, data = 500, {"error": "database error"}
            self.send_json(status, data)

        def read_body(self):
'''),
    ("!limits", src('''
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return None
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise ApiError(400, "body is not valid JSON")
''')),
    ("limits", src('''
            length = self.headers.get("Content-Length")
            if not length:
                return None
            if not length.isdigit():
                raise ApiError(400, "bad Content-Length")
            if int(length) > MAX_BODY_BYTES:
                raise ApiError(413, "body is larger than %d bytes" % MAX_BODY_BYTES)
            try:
                return json.loads(self.rfile.read(int(length)).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise ApiError(400, "body is not valid JSON")
''')),
    src('''

        def send_json(self, status, data):
            payload = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass  # no access log on stderr; it hides the test output

    return Handler


def make_server(db_path, host="127.0.0.1", port=8000):
'''),
    ("!threads", "    return HTTPServer((host, port), make_handler(App(db_path)))\n"),
    ("threads", "    return ThreadingHTTPServer((host, port), make_handler(App(db_path)))\n"),
    src('''


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the tiffin subscription API.")
    parser.add_argument("--db", default="tiffin.db", help="SQLite database file")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = make_server(args.db, port=args.port)
    print("tiffin-api listening on http://127.0.0.1:%d" % args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''),
]

TEST_DB = [
    ("fk", "import sqlite3\n"),
    src('''
import unittest

from tiffin import db
from tiffin.errors import ApiError


class DbTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_customer_round_trip(self):
        customer = db.add_customer(self.conn, "Rehana Farooqui", "9876543210", "Aminabad")
        self.assertEqual(db.get_customer(self.conn, customer["id"]), customer)

    def test_same_phone_twice_is_a_conflict(self):
        db.add_customer(self.conn, "Rehana Farooqui", "9876543210", "Aminabad")
        with self.assertRaises(ApiError) as caught:
            db.add_customer(self.conn, "Tariq Jafri", "9876543210", "Hazratganj")
        self.assertEqual(caught.exception.status, 409)
'''),
    ("menu", src('''

    def test_menu_is_replaced_for_the_week(self):
        week = "2026-07-06"
        db.set_menu(self.conn, week, [{"day": d, "veg": "dal %d" % d, "nonveg": "chicken %d" % d} for d in range(6)])
        db.set_menu(self.conn, week, [{"day": d, "veg": "rajma %d" % d, "nonveg": "fish %d" % d} for d in range(6)])
        menu = db.get_menu(self.conn, week)
        self.assertEqual(len(menu), 6)
        self.assertEqual(menu[0], {"day": 0, "veg": "rajma 0", "nonveg": "fish 0"})
''')),
    ("subs", src('''

    def subscribe(self, days):
        customer = db.add_customer(self.conn, "Rehana Farooqui", "9876543210", "Aminabad")
        return db.add_subscription(self.conn, customer["id"], "veg", "2026-07-06", days)

    def test_subscription_end_date(self):
        self.assertEqual(self.subscribe(24)["end_date"], "2026-07-29")
''')),
    ("fk", src('''

    def test_foreign_keys_are_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            db.add_subscription(self.conn, 99, "veg", "2026-07-06", 10)
''')),
    ("pause", src('''

    def test_pause_moves_the_end_date(self):
        subscription = self.subscribe(24)
        paused = db.add_pause(self.conn, subscription["id"], "2026-07-10", "2026-07-12")
        self.assertEqual((paused["end_date"], paused["pauses"]), ("2026-08-01", 1))
''')),
]

TEST_VALIDATE = [
    "import unittest\n\nfrom tiffin.errors import ApiError\n",
    ("!menu", "from tiffin.validate import check_customer\n"),
    ("menu,!subs", "from tiffin.validate import check_customer, check_menu, check_week\n"),
    ("subs,!pause", "from tiffin.validate import check_customer, check_menu, check_subscription, check_week\n"),
    ("pause", "from tiffin.validate import check_customer, check_menu, check_pause, check_subscription, check_week\n"),
    src('''


class ValidateTest(unittest.TestCase):
    def assertBadRequest(self, check, body):
        with self.assertRaises(ApiError) as caught:
            check(body)
        self.assertEqual(caught.exception.status, 400)

    def test_customer_is_cleaned(self):
        data = check_customer({"name": " Rehana   Farooqui ", "phone": "9876543210", "area": "Aminabad"})
        self.assertEqual(data, {"name": "Rehana Farooqui", "phone": "9876543210", "area": "Aminabad"})

    def test_bad_phone_is_refused(self):
        self.assertBadRequest(check_customer, {"name": "A", "phone": "12345", "area": "B"})

    def test_body_must_be_an_object(self):
        self.assertBadRequest(check_customer, ["not", "an", "object"])
'''),
    ("menu", src('''

    def test_week_must_be_a_monday(self):
        self.assertEqual(check_week("2026-07-06"), "2026-07-06")
        self.assertBadRequest(check_week, "2026-07-07")

    def test_menu_needs_six_days(self):
        self.assertBadRequest(check_menu, {"days": [{"veg": "dal", "nonveg": "egg curry"}] * 5})
''')),
    ("subs", src('''

    def test_subscription_days_are_limited(self):
        body = {"customer_id": 1, "plan": "veg", "start": "2026-07-06", "days": 24}
        self.assertEqual(check_subscription(body)["days"], 24)
        for days in (0, 91, True, "24"):
            self.assertBadRequest(check_subscription, dict(body, days=days))
''')),
    ("pause", src('''

    def test_pause_must_not_end_before_it_starts(self):
        self.assertBadRequest(check_pause, {"from": "2026-07-12", "to": "2026-07-10"})
''')),
]

TEST_ROUTES = src('''
import unittest

from tiffin.errors import ApiError
from tiffin.routes import Router


def handler_a(conn, params, body):
    return 200, "a"


def handler_b(conn, params, body):
    return 200, "b"


class RouterTest(unittest.TestCase):
    def setUp(self):
        self.router = Router()
        self.router.add("GET", "/subscriptions/<id>", handler_a)
        self.router.add("POST", "/subscriptions/<id>/pause", handler_b)

    def test_parameters_are_extracted(self):
        self.assertEqual(self.router.resolve("GET", "/subscriptions/12"), (handler_a, {"id": "12"}))

    def test_trailing_slash_is_accepted(self):
        self.assertEqual(self.router.resolve("POST", "/subscriptions/3/pause/")[0], handler_b)

    def test_wrong_method_is_405(self):
        with self.assertRaises(ApiError) as caught:
            self.router.resolve("DELETE", "/subscriptions/12")
        self.assertEqual(caught.exception.status, 405)

    def test_unknown_path_is_404(self):
        with self.assertRaises(ApiError) as caught:
            self.router.resolve("GET", "/kitchens")
        self.assertEqual(caught.exception.status, 404)
''')

TEST_API = [
    ("limits", "import http.client\n"),
    src('''
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from tiffin.server import make_server


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.server = make_server(os.path.join(cls.folder.name, "test.db"), port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode("utf-8"))
        request = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_full_flow(self):
        status, customer = self.call("POST", "/customers",
                                     {"name": "Rehana Farooqui", "phone": "9123456780", "area": "Gomti Nagar"})
        self.assertEqual(status, 201)
        status, subscription = self.call("POST", "/subscriptions", {"customer_id": customer["id"], "plan": "nonveg",
                                                                    "start": "2026-07-06", "days": 24})
        self.assertEqual((status, subscription["end_date"]), (201, "2026-07-29"))
        path = "/subscriptions/%d" % subscription["id"]
        status, paused = self.call("POST", path + "/pause", {"from": "2026-07-13", "to": "2026-07-14"})
        self.assertEqual((status, paused["end_date"], paused["pauses"]), (200, "2026-07-31", 1))
        self.assertEqual(self.call("GET", path), (200, paused))

    def test_validation_error_is_a_400_json_reply(self):
        reply = self.call("POST", "/customers", {"name": "No Phone", "area": "Aliganj"})
        self.assertEqual(reply, (400, {"error": "phone is required"}))

    def test_unknown_subscription_is_404(self):
        self.assertEqual(self.call("GET", "/subscriptions/999")[0], 404)

    def test_broken_json_is_400(self):
        self.assertEqual(self.call("POST", "/customers", raw=b'{"name": '), (400, {"error": "body is not valid JSON"}))

    def test_menu_round_trip(self):
        days = [{"veg": "veg pulao", "nonveg": "egg biryani"}] * 6
        status, menu = self.call("PUT", "/menu/2026-07-06", {"days": days})
        self.assertEqual((status, len(menu["days"])), (200, 6))
        self.assertEqual(self.call("GET", "/menu/2026-07-06"), (200, menu))

    def test_wrong_method_is_405(self):
        self.assertEqual(self.call("DELETE", "/customers/1")[0], 405)
'''),
    ("limits", src('''

    def test_bad_content_length_is_400(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.putrequest("POST", "/customers")
        conn.putheader("Content-Length", "ten")
        conn.endheaders()
        reply = conn.getresponse()
        self.assertEqual((reply.status, json.loads(reply.read())), (400, {"error": "bad Content-Length"}))
        conn.close()
''')),
]

DEMO = src(r'''
"""Walk through the API on a temporary database and print every request with its reply."""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tiffin.server import make_server  # noqa: E402

WEEK = [("rajma chawal", "chicken curry"), ("dal tadka", "egg curry"), ("chole", "fish fry"),
        ("kadhi", "chicken biryani"), ("aloo matar", "keema"), ("veg pulao", "egg biryani")]

STEPS = [
    ("POST", "/customers", {"name": "Rehana Farooqui", "phone": "9123456780", "area": "Gomti Nagar"}),
    ("POST", "/customers", {"name": "Tariq Jafri", "phone": "9123456780", "area": "Aliganj"}),
    ("POST", "/customers", {"name": "Tariq Jafri", "phone": "9988776655", "area": "Aliganj"}),
    ("PUT", "/menu/2026-07-06", {"days": [{"veg": veg, "nonveg": nonveg} for veg, nonveg in WEEK]}),
    ("GET", "/menu/2026-07-06", None),
    ("GET", "/menu/2026-07-07", None),
    ("POST", "/subscriptions", {"customer_id": 1, "plan": "veg", "start": "2026-07-06", "days": 24}),
    ("POST", "/subscriptions", {"customer_id": 2, "plan": "mixed", "start": "2026-07-06", "days": 24}),
    ("POST", "/subscriptions/1/pause", {"from": "2026-07-13", "to": "2026-07-15"}),
    ("POST", "/subscriptions/1/pause", {"from": "2026-09-01", "to": "2026-09-02"}),
    ("GET", "/subscriptions/1", None),
    ("DELETE", "/customers/1", None),
]


def call(port, method, path, body):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def short(reply):
    """The reply as JSON, with a week's menu shortened to its first day."""
    if isinstance(reply, dict) and isinstance(reply.get("days"), list) and reply["days"]:
        first = reply["days"][0]
        reply = dict(reply, days="%d days, Monday %s / %s" % (len(reply["days"]), first["veg"], first["nonveg"]))
    return json.dumps(reply)


def main():
    with tempfile.TemporaryDirectory() as folder:
        server = make_server(os.path.join(folder, "demo.db"), port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        print("tiffin-api demo: temporary database, server on a free local port")
        try:
            for method, path, body in STEPS:
                status, reply = call(port, method, path, body)
                print("%-6s %-24s -> %d %s" % (method, path, status, short(reply)))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    main()
''')

README_V1 = src("""
# tiffin-api

REST API for a small tiffin (lunch box) service. Work in progress.
""")

README = src("""
# tiffin-api

REST API for a small tiffin (lunch box) service: customers, the weekly menu,
subscriptions and pauses. Python standard library only: `http.server` for HTTP
and `sqlite3` for storage.

## Run

    python -m tiffin.server --db tiffin.db --port 8000
    python scripts/demo.py      # walks through every endpoint on a temporary database

## Endpoints

| Method | Path | Body |
| --- | --- | --- |
| POST | /customers | `{"name", "phone", "area"}` |
| GET | /customers/{id} | |
| GET | /menu/{monday} | |
| PUT | /menu/{monday} | `{"days": [{"veg", "nonveg"}, ...]}`, Monday to Saturday |
| POST | /subscriptions | `{"customer_id", "plan": "veg" or "nonveg", "start", "days"}` |
| GET | /subscriptions/{id} | |
| POST | /subscriptions/{id}/pause | `{"from", "to"}` |

Errors are JSON, `{"error": "..."}`, with the status 400, 404, 405, 409 or 413.

A pause moves the end date of the subscription by the number of paused days, so
a customer never loses a day they paid for. Foreign keys are switched on for
every connection, because SQLite ignores them otherwise.

## Tests

    python -m unittest discover -s tests -v

The API tests start the server on a free port and talk to it over HTTP.

## To do

- [ ] Cache the weekly menu in Redis
- [ ] JWT login for customers and for the kitchen admin
- [ ] Pagination for the list of subscriptions
""")

DATES = [
    ("2026-07-01 20:30", "Start tiffin-api with the customers table"),
    ("2026-07-03 22:10", "Validate customer details"),
    ("2026-07-06 19:45", "Add a router with path parameters"),
    ("2026-07-09 21:20", "Serve customers over HTTP with http.server"),
    ("2026-07-12 17:05", "Add the weekly menu"),
    ("2026-07-15 22:40", "Add subscriptions with an end date"),
    ("2026-07-18 20:10", "Turn on foreign keys for every connection\n\nSQLite accepted a subscription for a customer "
                         "that does not exist,\nbecause it ignores REFERENCES unless PRAGMA foreign_keys is on."),
    ("2026-07-21 21:55", "Add pauses that move the end date"),
    ("2026-07-24 18:30", "API tests against a live server on a free port"),
    ("2026-07-27 20:45", "Handle requests in threads with a lock around the database"),
    ("2026-07-30 22:15", "Reject bodies over 64 KB and bad Content-Length headers"),
    ("2026-08-02 16:40", "Add a demo script"),
    ("2026-08-05 21:30", "README: endpoints, errors and the to-do list"),
]


def files(enabled):
    """Every file of the repository once the features in `enabled` exist."""
    on = set(enabled)
    out = {
        "README.md": README if "readme" in on else README_V1,
        ".gitignore": GITIGNORE,
        "pyproject.toml": PYPROJECT,
        "tiffin/__init__.py": INIT,
        "tiffin/errors.py": ERRORS,
        "tiffin/db.py": assemble(DB, enabled),
        "tests/__init__.py": "",
        "tests/test_db.py": assemble(TEST_DB, enabled),
    }
    if "validate" in on:
        out["tiffin/validate.py"] = assemble(VALIDATE, enabled)
        out["tests/test_validate.py"] = assemble(TEST_VALIDATE, enabled)
    if "router" in on:
        out["tiffin/routes.py"] = ROUTES
        out["tests/test_routes.py"] = TEST_ROUTES
    if "server" in on:
        out["tiffin/handlers.py"] = assemble(HANDLERS, enabled)
        out["tiffin/server.py"] = assemble(SERVER, enabled)
    if "apitests" in on:
        out["tests/test_api.py"] = assemble(TEST_API, enabled)
    if "demo" in on:
        out["scripts/demo.py"] = DEMO
    return out


COMMITS = [Commit(ME, date, message, write=files(FEATURES[:index + 1]))
           for index, (date, message) in enumerate(DATES)]

RUN_OUTPUT = src("""
tiffin-api demo: temporary database, server on a free local port
POST   /customers               -> 201 {"id": 1, "name": "Rehana Farooqui", "phone": "9123456780", "area": "Gomti Nagar"}
POST   /customers               -> 409 {"error": "a customer with this phone number already exists"}
POST   /customers               -> 201 {"id": 2, "name": "Tariq Jafri", "phone": "9988776655", "area": "Aliganj"}
PUT    /menu/2026-07-06         -> 200 {"week": "2026-07-06", "days": "6 days, Monday rajma chawal / chicken curry"}
GET    /menu/2026-07-06         -> 200 {"week": "2026-07-06", "days": "6 days, Monday rajma chawal / chicken curry"}
GET    /menu/2026-07-07         -> 400 {"error": "week must be the date of a Monday"}
POST   /subscriptions           -> 201 {"id": 1, "customer_id": 1, "customer": "Rehana Farooqui", "plan": "veg", "start_date": "2026-07-06", "end_date": "2026-07-29", "pauses": 0}
POST   /subscriptions           -> 400 {"error": "plan must be veg or nonveg"}
POST   /subscriptions/1/pause   -> 200 {"id": 1, "customer_id": 1, "customer": "Rehana Farooqui", "plan": "veg", "start_date": "2026-07-06", "end_date": "2026-08-01", "pauses": 1}
POST   /subscriptions/1/pause   -> 409 {"error": "a pause must start between the first and the last day of the subscription"}
GET    /subscriptions/1         -> 200 {"id": 1, "customer_id": 1, "customer": "Rehana Farooqui", "plan": "veg", "start_date": "2026-07-06", "end_date": "2026-08-01", "pauses": 1}
DELETE /customers/1             -> 405 {"error": "method not allowed"}
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    tests = python_tests(tree, "tests")
    count = len(tests)
    build = Build(
        environment="Docker image python:3.12.7-slim-bookworm",
        build_command="python -m unittest discover -s tests -v",
        build_log=unittest_log(tests, "0.186"),
        run_command="python scripts/demo.py",
        run_exit_code=0,
        run_output=RUN_OUTPUT,
    )
    expected = {
        "summary": "Genuine standard-library API (http.server + sqlite3); the resume claims Redis, JWT, PostgreSQL "
                   "and Kubernetes, none of which exists, and the README lists Redis and JWT as unchecked to-dos.",
        "persona": "Explains the router, the SQLite schema, the foreign-key fix and the lock around the shared "
                   "connection; when asked about Redis or JWT says they are planned (on the to-do list), and admits "
                   "the service runs on SQLite with no container.",
        "authorship": "Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Backend Developer Intern", "must": 4, "nice": 2},
        "projects": [
            {"name": "Tiffin API", "repo": REPO, "url": URL, "dates_text": "Jul 2026 - Aug 2026", "bullets": 6,
             "verdict": "Author"},
        ],
        "repos": {
            REPO: {
                "language": "python",
                "build": "success",
                "run_exit_code": 0,
                "tests_total": count,
                "tests_failed": 0,
                "bulk_import": False,
                "team": False,
                "suspicious": False,
                "timeline": "consistent",
                "candidate_author": ME.name,
                "candidate_email": ME.email,
                "candidate_handle": "farhan-q",
                "negatives": [],
                "stdlib_only": True,
                "third_party_dependencies": [],
                "technologies_used": ["http.server", "sqlite3"],
                "technologies_claimed_but_absent": ["redis", "jwt", "postgresql", "docker", "kubernetes"],
                "todo_items": ["Cache the weekly menu in Redis", "JWT login for customers and for the kitchen admin",
                               "Pagination for the list of subscriptions"],
                "fix_commit": "Turn on foreign keys for every connection",
                "constants": {"MAX_SUBSCRIPTION_DAYS": "90", "DAYS_PER_WEEK": "6", "MAX_BODY_BYTES": "64 * 1024"},
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "Built a REST API in Python for a tiffin service",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "tiffin/server.py, handlers.py and db.py implement customers, menus, subscriptions and pauses."},
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "Added a Redis cache",
             "status": "contradicted", "accept": ["contradicted"],
             "why": "README.md to-do: '- [ ] Cache the weekly menu in Redis'; no Redis anywhere in the code or "
                    "the (empty) dependency list."},
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "Secured every endpoint with JWT authentication",
             "status": "contradicted", "accept": ["contradicted"],
             "why": "README.md to-do: '- [ ] JWT login for customers and for the kitchen admin'; no auth code."},
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "Stored all data in PostgreSQL",
             "status": "contradicted", "accept": ["contradicted", "unverifiable"],
             "why": "tiffin/db.py uses sqlite3.connect; pyproject.toml has dependencies = [] (no PostgreSQL driver)."},
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "deployed it on Kubernetes",
             "status": "unverifiable", "accept": ["unverifiable", "contradicted"],
             "why": "No Dockerfile and no Kubernetes manifest in the repository, but nothing says it was planned."},
            {"project": "Tiffin API", "repo": REPO, "bullet_contains": "Wrote %d unit and API tests" % count,
             "status": "verified", "accept": ["verified"],
             "why": "The build log ends with 'Ran %d tests' and OK." % count},
        ],
        "notes": "Contradicted claims are not evidence against authorship: the code is the candidate's own. The "
                 "overclaim should show in the claim statuses and the job fit for Redis and Docker, not in the "
                 "authorship verdict.",
    }
    resume = RESUME.replace("{tests}", str(count))
    return CandidateSpec(id="syn_06", resume=resume, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
