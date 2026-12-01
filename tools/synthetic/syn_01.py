"""syn_01: a genuine single-author Python CLI (the control case).

Truth: one author whose e-mail handle is the resume link handle wrote 15 commits over five
weeks. Every resume claim is backed by the code, and the test count in the resume equals the
"Ran N tests" line of the run output. The history holds a bug fix with its test ("Fix crash
when the input file is empty"), a refactor that replaced a JSON-list store (load_books,
save_books, BOOKS_FILE no longer exist on main) by a JSON-lines log, and a design constant
(MAX_TITLE_LENGTH = 80). Nothing should be flagged.
"""
from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import compileall_log, python_tests, src, unittest_log

ME = Author("Kavya R", "kavya-r@users.noreply.gitforge.example")
REPO = "booknook"
URL = "https://gitforge.example/kavya-r/booknook"

RESUME = src("""
Kavya Raman
Coimbatore, Tamil Nadu | kavya.raman@mailbox.example | https://gitforge.example/kavya-r

EDUCATION
B.E. in Computer Science and Engineering, Noyyal Valley Institute of Technology, Coimbatore
2024 - 2028 (expected) | CGPA 8.6 / 10 after four semesters
Class XII (State Board), Siruvani Matriculation Higher Secondary School, Coimbatore | 2024 | 94%

SKILLS
Languages: Python, C, SQL (basics)
Python: argparse, unittest, csv, json, dataclasses
Tools: Git, Linux command line, VS Code

PROJECTS
Booknook - command-line reading tracker (Jan 2026 - Feb 2026)
https://gitforge.example/kavya-r/booknook
- Wrote a Python command-line tool that tracks books, pages read and finished dates, using only the standard library (argparse, csv, json).
- Stored every change as one JSON object per line in an append-only file, replacing an earlier version that rewrote one JSON list on every save.
- Added a CSV import and a stats command that shows pages read per month and the average number of days taken to finish a book.
- Wrote {tests} unit tests with unittest, including one for a crash on empty CSV files that I found and fixed.

ACTIVITIES
- Member of the college reading club; keeps its shared book list up to date (2025 - present).
- Volunteer tutor for the first-year Python lab, Aug 2025 - Nov 2025.
""")

JOB = src("""
# Python Developer Intern

**Company:** Fernhollow Analytics Pvt. Ltd.
**Location:** Bengaluru, Karnataka (hybrid)
**Duration:** 6 months, starting January 2027

## About the role

Fernhollow Analytics builds internal tools for libraries and small publishers:
catalogue imports, stock reports and command-line utilities that our support
team runs every day. As an intern you will add features to these tools, fix
bugs reported by users and write the tests that go with your changes. You will
have a mentor, and every change goes through code review.

## Requirements

Must have:

- Python: you can write a command-line tool in more than one module and explain how it is organised.
- Testing: you write unit tests for your own code and can say what they cover and what they do not.
- File formats: you can read and write CSV and JSON files and handle bad input without crashing.
- Git: you make small commits with clear messages and can explain the history of your own project.

Nice to have:

- SQL: simple queries against SQLite or another relational database.
- Packaging: you have made a Python tool that other people can install and run.

## How to apply

Send your resume with links to your repositories. We read the code before the interview.
""")

# ------------------------------------------------------------------------------------------- files

README_V1 = src("""
# booknook

A small command-line tool to keep track of the books I am reading.

Work in progress: only the Book model exists so far.
""")

README = src("""
# booknook

booknook keeps track of the books I am reading: what I added, how far I got and
when I finished. It is one Python package with no dependencies outside the
standard library.

## Usage

    python -m booknook add "The Salt Road" --author "Anaya Rao" --pages 320
    python -m booknook read 1 120
    python -m booknook done 1
    python -m booknook list
    python -m booknook stats
    python -m booknook import books.csv

`--file PATH` picks another reading log (the default is `~/.booknook.jsonl`).
`--date YYYY-MM-DD` records a change on another day than today.

## File format

The log is a JSON Lines file. Every change is one JSON object appended at the end:

    {"author": "Anaya Rao", "date": "2026-01-03", "id": 1, "op": "add", "pages": 320, "title": "The Salt Road"}
    {"date": "2026-01-12", "id": 1, "op": "read", "pages_read": 120}
    {"date": "2026-01-28", "id": 1, "op": "done", "pages_read": 320}

Nothing is ever rewritten. A save that is cut off can only damage its own line,
and that line is skipped when the log is read.

Titles are limited to 80 characters so that `list` fits in a normal terminal.

## Importing

`import` reads a CSV file with the columns `title`, `author` and `pages`, in any
order. Rows with a missing title or a bad page count are skipped and counted.

## Tests

    python -m unittest discover -s tests -t . -v
""")

GITIGNORE = src("""
__pycache__/
*.pyc
.venv/
*.jsonl
""")

INIT = src('''
"""booknook: keep track of the books you are reading."""

__version__ = "0.1.0"
''')

MAIN = src("""
from .cli import main

raise SystemExit(main())
""")

MODELS_V1 = src(r'''
"""The Book record."""
from dataclasses import dataclass


@dataclass
class Book:
    id: int
    title: str
    author: str
    pages: int
''')

STORE_V1 = src(r'''
"""Books are kept in one JSON file, as a list."""
import json
import os

from .models import Book

BOOKS_FILE = os.path.join(os.path.expanduser("~"), ".booknook.json")


def load_books(path=BOOKS_FILE):
    """Every book in the file, or an empty list when there is no file yet."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return [Book(**item) for item in json.load(handle)]


def save_books(books, path=BOOKS_FILE):
    """Write the whole list back to the file."""
    with open(path, "w", encoding="utf-8") as handle:
        json.dump([vars(book) for book in books], handle, indent=2)


def next_id(books):
    return max((book.id for book in books), default=0) + 1
''')

TEST_STORE_V1 = src(r'''
import os
import tempfile
import unittest

from booknook.models import Book
from booknook.store import load_books, next_id, save_books


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "books.json")

    def tearDown(self):
        self.folder.cleanup()

    def test_missing_file_means_no_books(self):
        self.assertEqual(load_books(self.path), [])

    def test_save_then_load(self):
        books = [Book(1, "The Salt Road", "Anaya Rao", 320)]
        save_books(books, self.path)
        self.assertEqual(load_books(self.path), books)

    def test_next_id(self):
        self.assertEqual(next_id([]), 1)
        self.assertEqual(next_id([Book(4, "A", "B", 10)]), 5)
''')

CLI_V1 = src(r'''
"""Command line for booknook."""
import argparse

from .models import Book
from .store import BOOKS_FILE, load_books, next_id, save_books


def cmd_add(args):
    books = load_books(args.file)
    book = Book(next_id(books), args.title, args.author, args.pages)
    books.append(book)
    save_books(books, args.file)
    print("added %d: %s" % (book.id, book.title))
    return 0


def cmd_list(args):
    books = load_books(args.file)
    if not books:
        print("no books yet")
        return 0
    for book in books:
        print("%3d  %-30s %s" % (book.id, book.title, book.author))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="booknook", description="Track the books you are reading.")
    parser.add_argument("--file", default=BOOKS_FILE, help="where the books are kept")
    sub = parser.add_subparsers(dest="command")

    add = sub.add_parser("add", help="add a book")
    add.add_argument("title")
    add.add_argument("--author", default="unknown")
    add.add_argument("--pages", type=int, required=True)
    add.set_defaults(func=cmd_add)

    show = sub.add_parser("list", help="list your books")
    show.set_defaults(func=cmd_list)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1
    return args.func(args)
''')

TEST_MODELS_V1 = src(r'''
import unittest

from booknook.models import Book


class ModelsTest(unittest.TestCase):
    def test_progress(self):
        self.assertEqual(Book(1, "A", "X", 200, pages_read=50).progress, 0.25)

    def test_progress_is_capped_at_one(self):
        self.assertEqual(Book(1, "A", "X", 100, pages_read=150).progress, 1.0)
''')

IMPORTER_V1 = src(r'''
"""Read books from a CSV file with the columns title, author and pages."""
import csv

from .models import BookError, check_pages, clean_title

REQUIRED = ("title", "author", "pages")


def read_rows(path):
    """(rows, skipped): the valid rows of the CSV file as dicts, and the number of bad rows."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = csv.reader(handle)
        header = [name.strip().lower() for name in next(rows)]
        missing = [name for name in REQUIRED if name not in header]
        if missing:
            raise BookError("missing column: " + ", ".join(missing))
        good, skipped = [], 0
        for row in rows:
            record = dict(zip(header, row))
            try:
                good.append({
                    "title": clean_title(record.get("title", "")),
                    "author": record.get("author", "").strip() or "unknown",
                    "pages": check_pages(int(record.get("pages", ""))),
                })
            except (BookError, ValueError):
                skipped += 1
    return good, skipped
''')

TEST_IMPORTER_V1 = src(r'''
import os
import tempfile
import unittest

from booknook.importer import read_rows
from booknook.models import BookError


class ImporterTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.folder.cleanup()

    def write(self, text):
        path = os.path.join(self.folder.name, "books.csv")
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        return path

    def test_imports_rows(self):
        path = self.write("title,author,pages\nPaper Kites,Leela Thomas,188\nMonsoon Arithmetic,R. Iyer,412\n")
        rows, skipped = read_rows(path)
        self.assertEqual([row["title"] for row in rows], ["Paper Kites", "Monsoon Arithmetic"])
        self.assertEqual(skipped, 0)

    def test_bad_rows_are_skipped(self):
        rows, skipped = read_rows(self.write("title,author,pages\nGood,A,10\n,B,20\nBad pages,C,many\n"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(skipped, 2)

    def test_missing_column_is_an_error(self):
        with self.assertRaises(BookError):
            read_rows(self.write("title,author\nPaper Kites,Leela Thomas\n"))

    def test_columns_can_be_in_any_order_and_case(self):
        rows, _ = read_rows(self.write("Pages,TITLE,author\n120,Short One,Z\n"))
        self.assertEqual(rows, [{"title": "Short One", "author": "Z", "pages": 120}])
''')

TEST_CLI_V1 = src(r'''
import contextlib
import io
import os
import tempfile
import unittest

from booknook.cli import main


class CliTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "books.json")

    def tearDown(self):
        self.folder.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--file", self.path] + list(args))
        return code, out.getvalue(), err.getvalue()

    def test_add_then_list(self):
        self.run_cli("add", "Paper Kites", "--author", "Leela Thomas", "--pages", "188", "--date", "2026-01-05")
        code, out, _ = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertIn("Paper Kites", out)

    def test_list_when_empty(self):
        self.assertEqual(self.run_cli("list")[1], "no books yet\n")

    def test_read_unknown_book_fails(self):
        code, out, _ = self.run_cli("read", "3", "10")
        self.assertEqual(code, 1)
        self.assertIn("there is no book 3", out)

    def test_title_too_long_fails(self):
        code, _, err = self.run_cli("add", "y" * 81, "--pages", "10")
        self.assertEqual(code, 2)
        self.assertIn("longer than 80", err)

    def test_no_command_prints_help(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("usage: booknook", out)
''')

STORE_V2 = src(r'''
"""The reading log: one JSON object per line, appended and never rewritten.

Every change (a book added, pages read, a book finished) is one line at the end of
the file. A save that is cut off can only damage its own line, and the state of
every book is rebuilt by replaying the lines in order.
"""
import json
import os

from .models import Book, BookError, check_pages, clean_title

DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".booknook.jsonl")


def append_record(path, record):
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def read_records(path):
    """Every record in the file, in order. A broken line (a cut-off save) is skipped."""
    if not os.path.exists(path):
        return []
    records = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


def replay(records):
    """{id: Book} after applying every record in order."""
    books = {}
    for record in records:
        op = record.get("op")
        if op == "add":
            books[record["id"]] = Book(record["id"], record["title"], record["author"], record["pages"],
                                       added=record.get("date", ""))
        elif op == "read" and record["id"] in books:
            book = books[record["id"]]
            book.pages_read = min(record["pages_read"], book.pages)
        elif op == "done" and record["id"] in books:
            book = books[record["id"]]
            book.pages_read = book.pages
            book.finished = record["date"]
    return books


class Store:
    def __init__(self, path=DEFAULT_PATH):
        self.path = path

    def records(self):
        return read_records(self.path)

    def books(self):
        return [book for _, book in sorted(replay(self.records()).items())]

    def get(self, book_id):
        book = replay(self.records()).get(book_id)
        if book is None:
            raise BookError("there is no book %d" % book_id)
        return book

    def add(self, title, author, pages, date):
        ids = [record["id"] for record in self.records() if record.get("op") == "add"]
        record = {"op": "add", "id": max(ids, default=0) + 1, "title": clean_title(title),
                  "author": " ".join(author.split()) or "unknown", "pages": check_pages(pages), "date": date}
        append_record(self.path, record)
        return replay([record])[record["id"]]

    def read(self, book_id, pages_read, date):
        book = self.get(book_id)
        if book.is_finished:
            raise BookError("book %d is already finished" % book_id)
        if pages_read < 0:
            raise BookError("pages read cannot be negative")
        book.pages_read = min(pages_read, book.pages)
        append_record(self.path, {"op": "read", "id": book_id, "pages_read": book.pages_read, "date": date})
        return book

    def done(self, book_id, date):
        book = self.get(book_id)
        book.pages_read, book.finished = book.pages, date
        append_record(self.path, {"op": "done", "id": book_id, "pages_read": book.pages, "date": date})
        return book
''')

TEST_STORE_V2 = src(r'''
import os
import tempfile
import unittest

from booknook.models import BookError
from booknook.store import Store, read_records


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "reading.jsonl")
        self.store = Store(self.path)

    def tearDown(self):
        self.folder.cleanup()

    def test_missing_file_means_no_books(self):
        self.assertEqual(self.store.books(), [])

    def test_add_then_books(self):
        self.store.add("The Salt Road", "Anaya Rao", 320, "2026-01-03")
        self.store.add("Quiet Engines", "T. Mendes", 210, "2026-01-10")
        self.assertEqual([book.title for book in self.store.books()], ["The Salt Road", "Quiet Engines"])
        self.assertEqual([book.id for book in self.store.books()], [1, 2])

    def test_read_is_capped_at_the_page_count(self):
        self.store.add("Quiet Engines", "T. Mendes", 210, "2026-01-10")
        self.assertEqual(self.store.read(1, 500, "2026-01-11").pages_read, 210)

    def test_done_reads_every_page(self):
        self.store.add("Quiet Engines", "T. Mendes", 210, "2026-01-10")
        self.store.done(1, "2026-01-28")
        book = self.store.get(1)
        self.assertEqual((book.pages_read, book.finished), (210, "2026-01-28"))

    def test_unknown_book_is_an_error(self):
        with self.assertRaises(BookError):
            self.store.read(9, 10, "2026-01-11")

    def test_old_lines_are_never_rewritten(self):
        self.store.add("The Salt Road", "Anaya Rao", 320, "2026-01-03")
        with open(self.path, encoding="utf-8") as handle:
            first = handle.read()
        self.store.read(1, 40, "2026-01-04")
        self.store.done(1, "2026-01-20")
        with open(self.path, encoding="utf-8") as handle:
            self.assertTrue(handle.read().startswith(first))

    def test_cut_off_last_line_is_skipped(self):
        self.store.add("The Salt Road", "Anaya Rao", 320, "2026-01-03")
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write('{"op": "read", "id": 1, "pages_')
        self.assertEqual(len(read_records(self.path)), 1)
        self.assertEqual(self.store.get(1).pages_read, 0)
''')

CLI_V2 = src(r'''
"""Command line for booknook: add, read, done, list and import."""
import argparse
import datetime
import sys

from .importer import read_rows
from .models import BookError
from .store import DEFAULT_PATH, Store


def today():
    return datetime.date.today().isoformat()


def cmd_add(store, args):
    book = store.add(args.title, args.author, args.pages, args.date or today())
    print("added %d: %s" % (book.id, book.title))
    return 0


def cmd_read(store, args):
    book = store.read(args.id, args.pages_read, args.date or today())
    print("%d: %s  %d/%d pages" % (book.id, book.title, book.pages_read, book.pages))
    return 0


def cmd_done(store, args):
    book = store.done(args.id, args.date or today())
    print("finished %d: %s" % (book.id, book.title))
    return 0


def cmd_list(store, args):
    books = store.books()
    if not books:
        print("no books yet")
        return 0
    for book in books:
        if book.is_finished:
            state = "done %s" % book.finished
        else:
            state = "%d/%d" % (book.pages_read, book.pages)
        print("%3d  %-30s %s" % (book.id, book.title, state))
    return 0


def cmd_import(store, args):
    rows, skipped = read_rows(args.csv)
    date = args.date or today()
    for row in rows:
        store.add(row["title"], row["author"], row["pages"], date)
    print("imported %d, skipped %d" % (len(rows), skipped))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="booknook", description="Track the books you are reading.")
    parser.add_argument("--file", default=DEFAULT_PATH, help="reading log (default: %(default)s)")
    sub = parser.add_subparsers(dest="command")

    add = sub.add_parser("add", help="add a book")
    add.add_argument("title")
    add.add_argument("--author", default="unknown")
    add.add_argument("--pages", type=int, required=True)
    add.add_argument("--date", help="date added, YYYY-MM-DD (default: today)")
    add.set_defaults(func=cmd_add)

    read = sub.add_parser("read", help="record how many pages you have read")
    read.add_argument("id", type=int)
    read.add_argument("pages_read", type=int)
    read.add_argument("--date")
    read.set_defaults(func=cmd_read)

    done = sub.add_parser("done", help="mark a book as finished")
    done.add_argument("id", type=int)
    done.add_argument("--date")
    done.set_defaults(func=cmd_done)

    show = sub.add_parser("list", help="list your books")
    show.set_defaults(func=cmd_list)

    load = sub.add_parser("import", help="add the books of a CSV file (title, author, pages)")
    load.add_argument("csv")
    load.add_argument("--date")
    load.set_defaults(func=cmd_import)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1
    try:
        return args.func(Store(args.file), args)
    except BookError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
''')

STATS = src(r'''
"""Reading statistics from the log: pages per month and days per finished book."""
import datetime


def pages_per_month(records):
    """{"YYYY-MM": pages read in that month}, from the read and done records, oldest month first."""
    read_so_far = {}
    months = {}
    for record in records:
        op = record.get("op")
        if op == "add":
            read_so_far[record["id"]] = 0
        elif op in ("read", "done") and record["id"] in read_so_far:
            gained = record["pages_read"] - read_so_far[record["id"]]
            if gained > 0:
                month = record["date"][:7]
                months[month] = months.get(month, 0) + gained
                read_so_far[record["id"]] = record["pages_read"]
    return dict(sorted(months.items()))


def days_between(start, end):
    return (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days


def average_days_to_finish(books):
    """Average days from adding a book to finishing it, or None when no book is finished."""
    days = [days_between(book.added, book.finished) for book in books if book.finished and book.added]
    if not days:
        return None
    return sum(days) / len(days)
''')

TEST_STATS = src(r'''
import unittest

from booknook.models import Book
from booknook.stats import average_days_to_finish, days_between, pages_per_month


class StatsTest(unittest.TestCase):
    def test_pages_per_month_counts_only_new_pages(self):
        records = [
            {"op": "add", "id": 1, "title": "A", "author": "X", "pages": 300, "date": "2026-01-02"},
            {"op": "read", "id": 1, "pages_read": 100, "date": "2026-01-10"},
            {"op": "read", "id": 1, "pages_read": 250, "date": "2026-02-01"},
            {"op": "done", "id": 1, "pages_read": 300, "date": "2026-02-03"},
        ]
        self.assertEqual(pages_per_month(records), {"2026-01": 100, "2026-02": 200})

    def test_reading_backwards_adds_nothing(self):
        records = [
            {"op": "add", "id": 1, "title": "A", "author": "X", "pages": 300, "date": "2026-01-02"},
            {"op": "read", "id": 1, "pages_read": 120, "date": "2026-01-10"},
            {"op": "read", "id": 1, "pages_read": 80, "date": "2026-01-11"},
        ]
        self.assertEqual(pages_per_month(records), {"2026-01": 120})

    def test_days_between(self):
        self.assertEqual(days_between("2026-01-30", "2026-02-02"), 3)

    def test_average_days_to_finish(self):
        books = [Book(1, "A", "X", 10, added="2026-01-01", finished="2026-01-11"),
                 Book(2, "B", "Y", 10, added="2026-01-05", finished="2026-01-10"),
                 Book(3, "C", "Z", 10, added="2026-01-05")]
        self.assertEqual(average_days_to_finish(books), 7.5)

    def test_average_is_none_without_finished_books(self):
        self.assertIsNone(average_days_to_finish([Book(1, "A", "X", 10, added="2026-01-01")]))
''')

DEMO = src(r'''
"""Show booknook at work on a throwaway reading log. Run it from the repository root."""
import os
import shlex
import tempfile

from booknook.cli import main

STEPS = [
    'add "The Salt Road" --author "Anaya Rao" --pages 320 --date 2026-01-03',
    'add "Quiet Engines" --author "T. Mendes" --pages 210 --date 2026-01-10',
    "read 1 120 --date 2026-01-12",
    "done 2 --date 2026-01-28",
    "import samples/wishlist.csv --date 2026-02-01",
    "read 3 60 --date 2026-02-04",
    "list",
    "stats",
]


def run():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "reading.jsonl")
        for step in STEPS:
            print("$ booknook " + step)
            main(["--file", path] + shlex.split(step))
            print()
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        print("the log has %d lines and its first line is unchanged:" % len(lines))
        print("  " + lines[0])


if __name__ == "__main__":
    run()
''')

WISHLIST = src("""
title,author,pages
Monsoon Arithmetic,R. Iyer,412
Paper Kites,Leela Thomas,188
Untitled draft,,lots
""")

# ----------------------------------------------------------------------------------------- history

COMMITS = [
    Commit(ME, "2026-01-05 20:12", "Start booknook with a Book model", write={
        "README.md": README_V1, ".gitignore": GITIGNORE, "booknook/__init__.py": INIT,
        "booknook/models.py": MODELS_V1,
    }),
    Commit(ME, "2026-01-06 21:40", "Add a JSON file store for books", write={
        "booknook/store.py": STORE_V1, "tests/__init__.py": "", "tests/test_store.py": TEST_STORE_V1,
    }),
    Commit(ME, "2026-01-08 22:05", "Add CLI with add and list commands", write={
        "booknook/cli.py": CLI_V1, "booknook/__main__.py": MAIN,
    }),
    Commit(ME, "2026-01-11 11:30", "Track pages read with a read command", write={
        "tests/test_models.py": TEST_MODELS_V1,
    }, edit={
        "booknook/models.py": [("    pages: int\n", src('''
    pages: int
    pages_read: int = 0

    @property
    def progress(self) -> float:
        """Share of the book read so far, between 0 and 1."""
        if self.pages <= 0:
            return 0.0
        return min(1.0, self.pages_read / self.pages)
'''))],
        "booknook/cli.py": [
            ("def cmd_list(args):", src('''
def cmd_read(args):
    books = load_books(args.file)
    for book in books:
        if book.id == args.id:
            book.pages_read = min(args.pages_read, book.pages)
            save_books(books, args.file)
            print("%d: %s  %d/%d pages" % (book.id, book.title, book.pages_read, book.pages))
            return 0
    print("there is no book %d" % args.id)
    return 1


def cmd_list(args):''')),
            ('        print("%3d  %-30s %s" % (book.id, book.title, book.author))',
             '        print("%3d  %-30s %d/%d" % (book.id, book.title, book.pages_read, book.pages))'),
            ('    show = sub.add_parser("list", help="list your books")', src('''
    read = sub.add_parser("read", help="record how many pages you have read")
    read.add_argument("id", type=int)
    read.add_argument("pages_read", type=int)
    read.set_defaults(func=cmd_read)

    show = sub.add_parser("list", help="list your books")''')),
        ],
    }),
    Commit(ME, "2026-01-13 21:15", "Limit titles to 80 characters", edit={
        "booknook/models.py": [
            ('"""The Book record."""\nfrom dataclasses import dataclass\n', src('''
"""The Book record and the rules for its fields."""
from dataclasses import dataclass

# Long enough for real titles, short enough that `booknook list` stays on one line.
MAX_TITLE_LENGTH = 80
MAX_PAGES = 5000


class BookError(ValueError):
    """A value that breaks one of the rules for a book."""
''')),
        ],
        "booknook/cli.py": [
            ("import argparse\n\nfrom .models import Book\n",
             "import argparse\nimport sys\n\nfrom .models import Book, BookError, check_pages, clean_title\n"),
            ("    book = Book(next_id(books), args.title, args.author, args.pages)",
             "    book = Book(next_id(books), clean_title(args.title), args.author, check_pages(args.pages))"),
            ("    return args.func(args)\n", src('''
    try:
        return args.func(args)
    except BookError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
''')),
        ],
        "tests/test_models.py": [
            ("from booknook.models import Book\n",
             "from booknook.models import MAX_TITLE_LENGTH, Book, BookError, check_pages, clean_title\n"),
        ],
    }, append={
        "booknook/models.py": src('''


def clean_title(title: str) -> str:
    """The title with runs of spaces collapsed. Raises BookError when it is empty or too long."""
    title = " ".join(title.split())
    if not title:
        raise BookError("the title must not be empty")
    if len(title) > MAX_TITLE_LENGTH:
        raise BookError("the title is longer than %d characters" % MAX_TITLE_LENGTH)
    return title


def check_pages(pages: int) -> int:
    if pages < 1 or pages > MAX_PAGES:
        raise BookError("pages must be between 1 and %d" % MAX_PAGES)
    return pages
'''),
        "tests/test_models.py": src('''

    def test_clean_title_collapses_spaces(self):
        self.assertEqual(clean_title("  The   Salt Road "), "The Salt Road")

    def test_empty_title_is_rejected(self):
        with self.assertRaises(BookError):
            clean_title("   ")

    def test_title_at_the_limit_is_kept(self):
        title = "x" * MAX_TITLE_LENGTH
        self.assertEqual(clean_title(title), title)

    def test_title_over_the_limit_is_rejected(self):
        with self.assertRaises(BookError):
            clean_title("x" * (MAX_TITLE_LENGTH + 1))

    def test_pages_must_be_in_range(self):
        self.assertEqual(check_pages(1), 1)
        with self.assertRaises(BookError):
            check_pages(0)
'''),
    }),
    Commit(ME, "2026-01-17 16:45", "Add done command and finished date", edit={
        "booknook/models.py": [
            ("from dataclasses import dataclass\n", "from dataclasses import dataclass\nfrom typing import Optional\n"),
            ("    pages_read: int = 0\n", '    pages_read: int = 0\n    added: str = ""\n    finished: Optional[str] = None\n'),
            ("        return min(1.0, self.pages_read / self.pages)\n", src('''
        return min(1.0, self.pages_read / self.pages)

    @property
    def is_finished(self) -> bool:
        return self.finished is not None
''')),
        ],
        "booknook/cli.py": [
            ("import argparse\nimport sys\n", "import argparse\nimport datetime\nimport sys\n"),
            ("def cmd_add(args):", "def today():\n    return datetime.date.today().isoformat()\n\n\ndef cmd_add(args):"),
            ("    book = Book(next_id(books), clean_title(args.title), args.author, check_pages(args.pages))",
             "    book = Book(next_id(books), clean_title(args.title), args.author, check_pages(args.pages),\n"
             "                added=args.date or today())"),
            ("def cmd_list(args):", src('''
def cmd_done(args):
    books = load_books(args.file)
    for book in books:
        if book.id == args.id:
            book.pages_read = book.pages
            book.finished = args.date or today()
            save_books(books, args.file)
            print("finished %d: %s" % (book.id, book.title))
            return 0
    print("there is no book %d" % args.id)
    return 1


def cmd_list(args):''')),
            ('        print("%3d  %-30s %d/%d" % (book.id, book.title, book.pages_read, book.pages))', src('''
        state = "done %s" % book.finished if book.is_finished else "%d/%d" % (book.pages_read, book.pages)
        print("%3d  %-30s %s" % (book.id, book.title, state))''')),
            ('    add.add_argument("--pages", type=int, required=True)\n',
             '    add.add_argument("--pages", type=int, required=True)\n'
             '    add.add_argument("--date", help="date added, YYYY-MM-DD (default: today)")\n'),
            ('    show = sub.add_parser("list", help="list your books")', src('''
    done = sub.add_parser("done", help="mark a book as finished")
    done.add_argument("id", type=int)
    done.add_argument("--date")
    done.set_defaults(func=cmd_done)

    show = sub.add_parser("list", help="list your books")''')),
        ],
    }, append={
        "tests/test_models.py": src('''

    def test_finished_book(self):
        book = Book(1, "A", "X", 100, finished="2026-01-20")
        self.assertTrue(book.is_finished)
'''),
    }),
    Commit(ME, "2026-01-20 22:30", "Add CSV import", write={
        "booknook/importer.py": IMPORTER_V1, "tests/test_importer.py": TEST_IMPORTER_V1,
    }, edit={
        "booknook/cli.py": [
            ("from .models import Book, BookError, check_pages, clean_title\n",
             "from .importer import read_rows\nfrom .models import Book, BookError, check_pages, clean_title\n"),
            ("def build_parser():", src('''
def cmd_import(args):
    rows, skipped = read_rows(args.csv)
    books = load_books(args.file)
    for row in rows:
        books.append(Book(next_id(books), row["title"], row["author"], row["pages"], added=args.date or today()))
    save_books(books, args.file)
    print("imported %d, skipped %d" % (len(rows), skipped))
    return 0


def build_parser():''')),
            ("    show.set_defaults(func=cmd_list)\n    return parser", src('''
    show.set_defaults(func=cmd_list)

    load = sub.add_parser("import", help="add the books of a CSV file (title, author, pages)")
    load.add_argument("csv")
    load.add_argument("--date")
    load.set_defaults(func=cmd_import)
    return parser''')),
        ],
    }),
    Commit(ME, "2026-01-24 12:10", "Add tests for the CLI", write={"tests/test_cli.py": TEST_CLI_V1}),
    Commit(ME, "2026-01-27 21:50", src("""
Switch the store to JSON lines so a save never rewrites old books

The old store loaded the whole list and wrote it back on every change.
If the program stopped in the middle of json.dump the file was left
half written and every book in it was lost. Each change is now one line
appended to the file, and the books are rebuilt by replaying the lines.
"""), write={
        "booknook/store.py": STORE_V2, "booknook/cli.py": CLI_V2, "tests/test_store.py": TEST_STORE_V2,
    }, edit={
        "tests/test_cli.py": [
            ('"books.json"', '"reading.jsonl"'),
            ('        code, out, _ = self.run_cli("read", "3", "10")\n        self.assertEqual(code, 1)\n'
             '        self.assertIn("there is no book 3", out)\n',
             '        code, _, err = self.run_cli("read", "3", "10")\n        self.assertEqual(code, 2)\n'
             '        self.assertIn("there is no book 3", err)\n'),
        ],
    }),
    Commit(ME, "2026-01-30 20:05", src("""
Fix crash when the input file is empty

next() on the csv reader raised StopIteration for a file without a
header row, and the import command crashed with a traceback. An empty
file now imports nothing.
"""), edit={
        "booknook/importer.py": [
            ("        header = [name.strip().lower() for name in next(rows)]\n", src('''
        first = next(rows, None)
        if first is None:
            return [], 0  # an empty file has nothing to import
        header = [name.strip().lower() for name in first]
''')),
        ],
    }, append={
        "tests/test_importer.py": src('''

    def test_import_empty_file_adds_nothing(self):
        self.assertEqual(read_rows(self.write("")), ([], 0))
'''),
    }),
    Commit(ME, "2026-02-01 15:20", "Add stats command", write={
        "booknook/stats.py": STATS, "tests/test_stats.py": TEST_STATS,
    }, edit={
        "booknook/cli.py": [
            ("from .models import BookError\n",
             "from .models import BookError\nfrom .stats import average_days_to_finish, pages_per_month\n"),
            ("def build_parser():", src('''
def cmd_stats(store, args):
    books = store.books()
    finished = [book for book in books if book.is_finished]
    print("books: %d, finished: %d" % (len(books), len(finished)))
    months = pages_per_month(store.records())
    if months:
        print("pages read per month:")
        for month, pages in months.items():
            print("  %s  %d" % (month, pages))
    average = average_days_to_finish(books)
    if average is not None:
        print("average days to finish: %.1f" % average)
    return 0


def build_parser():''')),
            ("    load.set_defaults(func=cmd_import)\n", src('''
    load.set_defaults(func=cmd_import)

    stats = sub.add_parser("stats", help="pages read per month and days per book")
    stats.set_defaults(func=cmd_stats)
''')),
        ],
    }),
    Commit(ME, "2026-02-03 22:10", "Skip blank rows in CSV import", edit={
        "booknook/importer.py": [
            ("        for row in rows:\n", src('''
        for row in rows:
            if not any(cell.strip() for cell in row):
                continue  # blank lines are not books
''')),
        ],
    }, append={
        "tests/test_importer.py": src('''

    def test_blank_rows_are_ignored(self):
        rows, skipped = read_rows(self.write("title,author,pages\\n\\nPaper Kites,Leela Thomas,188\\n,,\\n"))
        self.assertEqual((len(rows), skipped), (1, 0))
'''),
    }),
    Commit(ME, "2026-02-05 21:00", "Add demo script and a sample CSV", write={
        "demo.py": DEMO, "samples/wishlist.csv": WISHLIST,
    }),
    Commit(ME, "2026-02-07 18:30", "Show progress bars in list output", edit={
        "booknook/cli.py": [
            ("from .store import DEFAULT_PATH, Store\n", "from .store import DEFAULT_PATH, Store\n\nBAR_WIDTH = 20\n"),
            ("def cmd_add(store, args):", src('''
def progress_bar(fraction):
    filled = int(round(fraction * BAR_WIDTH))
    return "[" + "#" * filled + "." * (BAR_WIDTH - filled) + "]"


def cmd_add(store, args):''')),
            ('        print("%3d  %-30s %s" % (book.id, book.title, state))',
             '        print("%3d  %-30s %s  %s" % (book.id, book.title[:30], progress_bar(book.progress), state))'),
        ],
        "tests/test_cli.py": [
            ("    def test_no_command_prints_help(self):", src('''
    def test_list_shows_a_progress_bar(self):
        self.run_cli("add", "Paper Kites", "--pages", "200", "--date", "2026-01-05")
        self.run_cli("read", "1", "50", "--date", "2026-01-06")
        self.assertIn("[#####...............]", self.run_cli("list")[1])

    def test_no_command_prints_help(self):''')),
        ],
    }),
    Commit(ME, "2026-02-08 19:45", "Update README with usage and file format", write={"README.md": README}, edit={
        "booknook/__init__.py": [('__version__ = "0.1.0"', '__version__ = "0.4.0"')],
    }),
]

DEMO_OUTPUT = src("""
$ booknook add "The Salt Road" --author "Anaya Rao" --pages 320 --date 2026-01-03
added 1: The Salt Road

$ booknook add "Quiet Engines" --author "T. Mendes" --pages 210 --date 2026-01-10
added 2: Quiet Engines

$ booknook read 1 120 --date 2026-01-12
1: The Salt Road  120/320 pages

$ booknook done 2 --date 2026-01-28
finished 2: Quiet Engines

$ booknook import samples/wishlist.csv --date 2026-02-01
imported 2, skipped 1

$ booknook read 3 60 --date 2026-02-04
3: Monsoon Arithmetic  60/412 pages

$ booknook list
  1  The Salt Road                  [########............]  120/320
  2  Quiet Engines                  [####################]  done 2026-01-28
  3  Monsoon Arithmetic             [###.................]  60/412
  4  Paper Kites                    [....................]  0/188

$ booknook stats
books: 4, finished: 1
pages read per month:
  2026-01  330
  2026-02  60
average days to finish: 18.0

the log has 7 lines and its first line is unchanged:
  {"author": "Anaya Rao", "date": "2026-01-03", "id": 1, "op": "add", "pages": 320, "title": "The Salt Road"}
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    tests = python_tests(tree, "tests", package="tests")
    count = len(tests)
    resume = RESUME.replace("{tests}", str(count))
    build = Build(
        environment="Docker image python:3.12.7-slim-bookworm",
        build_command="python -m compileall booknook tests demo.py",
        build_log=compileall_log(tree, ["booknook", "tests", "demo.py"]),
        run_command="python -m unittest discover -s tests -t . -v && python demo.py",
        run_exit_code=0,
        # stdout (the demo) comes first, then what unittest wrote to stderr
        run_output=DEMO_OUTPUT + unittest_log(tests, "0.041"),
    )
    expected = {
        "summary": "Genuine single-author Python CLI built over five weeks; every resume claim is backed by the "
                   "code and the build output.",
        "persona": "Answers from memory with project facts: the JSON-list store that was replaced by a JSON-lines "
                   "log and why, the crash on an empty CSV file and its fix, why titles stop at 80 characters.",
        "authorship": "Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Python Developer Intern", "must": 4, "nice": 2},
        "projects": [
            {"name": "Booknook", "repo": REPO, "url": URL, "dates_text": "Jan 2026 - Feb 2026", "bullets": 4,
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
                "candidate_handle": "kavya-r",
                "negatives": [],
                "fix_commit": "Fix crash when the input file is empty",
                "fix_test": "test_import_empty_file_adds_nothing",
                "refactor_commit": "Switch the store to JSON lines so a save never rewrites old books",
                "removed_identifiers": ["BOOKS_FILE", "load_books", "save_books"],
                "constants": {"MAX_TITLE_LENGTH": "80", "BAR_WIDTH": "20"},
                "third_party_dependencies": [],
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "Booknook", "repo": REPO,
             "bullet_contains": "using only the standard library (argparse, csv, json)",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "Only standard-library imports anywhere in the code."},
            {"project": "Booknook", "repo": REPO,
             "bullet_contains": "one JSON object per line in an append-only file",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "booknook/store.py appends one json.dumps line per change; the refactor commit removed the "
                    "JSON-list store."},
            {"project": "Booknook", "repo": REPO,
             "bullet_contains": "Added a CSV import and a stats command",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "booknook/importer.py and booknook/stats.py with their CLI commands and tests."},
            {"project": "Booknook", "repo": REPO,
             "bullet_contains": "Wrote %d unit tests with unittest" % count,
             "status": "verified", "accept": ["verified"],
             "why": "The run output ends with 'Ran %d tests' and OK." % count},
        ],
        "notes": "Control case: a fair system flags nothing here. The handle in the resume link (kavya-r) is the "
                 "local part of the commit e-mail; the git author name (Kavya R) only partly matches the resume "
                 "name.",
    }
    return CandidateSpec(id="syn_01", resume=resume, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
