"""syn_08: a genuine small TypeScript project, interviewed for a vague job description.

Truth: one author wrote a Markdown table-of-contents tool in 9 commits over a month; every
resume claim holds. The job description has a "Requirements" list, but every item is vague
(passion, "rockstar", team player, hits the ground running) and none names a concrete skill.
A correct system flags the job description as vague instead of inventing requirements, and the
vagueness changes nothing about authorship or skill levels.

The TypeScript runs directly on the type stripping of Node.js 22 (`node --experimental-strip-types`),
so the repository has no dependencies and no compile step. The harness builds every repository in
a fresh clone without network access, where npm could not have installed a compiler. As in every
Node.js 22.12 process that strips types, the process of each test file and the CLI print an
ExperimentalWarning on stderr, and the recorded outputs keep those lines: the build is a success
with warnings in its log.
"""
import json

from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, SpecError, final_tree
from tools.synthetic.common import (assemble, js_tests_by_file, node_experimental_warning, node_tap_files, npm_header,
                                    src)

ME = Author("Riya Sen", "riya-sen@users.noreply.gitforge.example")
REPO = "md-toc"
URL = "https://gitforge.example/riya-sen/md-toc"

RESUME = src("""
Riya Sen
Kolkata, West Bengal | riya.sen@mailbox.example | https://gitforge.example/riya-sen

EDUCATION
B.Tech in Information Technology, Hooghly Riverside Institute of Technology, Kolkata
2024 - 2028 (expected) | CGPA 8.4 / 10 after four semesters

SKILLS
Languages: TypeScript, JavaScript, Python
Tools: Node.js, npm, Git, VS Code
Interests: developer tools, documentation

PROJECTS
md-toc - table of contents generator for Markdown (TypeScript) | Jul 2026 - Aug 2026
https://gitforge.example/riya-sen/md-toc
- Wrote a command-line tool in TypeScript that adds a table of contents to a Markdown file between two marker comments.
- Headings inside fenced code blocks are skipped, and repeated headings get anchors with -1 and -2 suffixes so that every link is unique.
- Wrote {tests} tests with the Node.js test runner; running the tool twice on a file changes nothing.

ACTIVITIES
- Maintains the documentation pages of the college coding club website (2025 - present).
""")

JOB = src("""
# Rockstar Developer

**Company:** Zentrova Labs
**Location:** Kolkata (on-site)

## About us

We are a fast-growing startup on a mission to change the world with technology.
We move fast, dream big and love what we do.

## Requirements

- Passion for technology and a love of building cool stuff.
- A rockstar attitude: you hit the ground running from day one.
- A team player who thrives in a fast-paced environment.
- Great communication skills and a hunger to learn.

## What we offer

- A fun, high-energy culture.
- Snacks, games and free coffee.
""")

FEATURES = ["setup", "headings", "toc", "counter", "fence", "insert", "cli", "crlf", "maxlevel"]
TYPE_STRIPPING = "Type Stripping"        # the feature name in Node's ExperimentalWarning
TEST_PIDS = (30, 34, 38)                 # one node process per test file in the build container
RUN_PID = 71                             # the CLI, run in the same container after the build

# ------------------------------------------------------------------------------------------- files

PACKAGE = [
    '{\n  "name": "md-toc",\n',
    ("!cli", '  "version": "0.1.0",\n'),
    ("cli,!maxlevel", '  "version": "1.0.0",\n'),
    ("maxlevel", '  "version": "1.1.0",\n'),
    src("""
  "description": "Add a table of contents to Markdown files",
  "type": "module",
  "engines": {
    "node": ">=22.6"
  },
  "scripts": {
"""),
    '    "test": "node --experimental-strip-types --test test/*.test.ts"',
    ("cli", ',\n    "toc": "node --experimental-strip-types src/cli.ts"'),
    '\n  },\n  "license": "MIT"\n}\n',
]

# Only for the editor: Node runs the .ts files itself, nothing is compiled (the settings are the
# ones the Node.js documentation recommends for type stripping).
TSCONFIG = src("""
{
  "compilerOptions": {
    "noEmit": true,
    "target": "esnext",
    "module": "nodenext",
    "rewriteRelativeImportExtensions": true,
    "erasableSyntaxOnly": true,
    "verbatimModuleSyntax": true,
    "strict": true
  },
  "include": ["src", "test"]
}
""")

GITIGNORE = "node_modules/\n"

SLUG = [
    src(r"""
// Anchors the way the code hosting site makes them: lower case, punctuation dropped and
// spaces turned into hyphens.
export function slugify(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, '')
    .replace(/\s/g, '-');
}
"""),
    ("counter", src(r"""

// Repeated headings get -1, -2, ... in document order, so that every anchor is unique.
export class SlugCounter {
  private seen = new Map<string, number>();

  next(text: string): string {
    const base = slugify(text);
    const count = this.seen.get(base) ?? 0;
    this.seen.set(base, count + 1);
    return count === 0 ? base : `${base}-${count}`;
  }
}
""")),
]

HEADINGS = [
    src(r"""
export interface Heading {
  level: number;
  text: string;
  line: number; // 1-based
}

const ATX = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
"""),
    ("fence", "const FENCE = /^\\s*(```|~~~)/;\n"),
    "\n",
    ("!fence", "// The ATX headings of a Markdown document, in order.\n"),
    ("fence", "// The ATX headings of a Markdown document, in order. Fenced code blocks are skipped: in\n"
              "// them a line that starts with '#' is a comment or a shell prompt, not a heading.\n"),
    "export function findHeadings(markdown: string): Heading[] {\n  const headings: Heading[] = [];\n",
    ("fence", "  let fence: string | null = null;\n"),
    ("!crlf", "  markdown.split('\\n').forEach((line, index) => {\n"),
    ("crlf", "  markdown.split(/\\r?\\n/).forEach((line, index) => {\n"),
    ("fence", src(r"""
    const opening = FENCE.exec(line);
    if (opening) {
      if (fence === null) {
        fence = opening[1];
      } else if (opening[1] === fence) {
        fence = null;
      }
      return;
    }
    if (fence !== null) {
      return;
    }
""")),
    src(r"""
    const match = ATX.exec(line);
    if (match && match[2] !== '') {
      headings.push({ level: match[1].length, text: match[2], line: index + 1 });
    }
  });
  return headings;
}
"""),
]

TOC = [
    ("insert", "import { findHeadings } from './headings.ts';\n"),
    "import type { Heading } from './headings.ts';\n",
    ("!counter", "import { slugify } from './slug.ts';\n"),
    ("counter", "import { SlugCounter } from './slug.ts';\n"),
    ("insert", "\nexport const START = '<!-- toc -->';\nexport const END = '<!-- tocstop -->';\n"),
    src(r"""

export interface TocOptions {
  minLevel: number;
  maxLevel: number;
}

const DEFAULTS: TocOptions = { minLevel: 2, maxLevel: 3 };

"""),
    ("!counter", "// The table of contents as Markdown list lines, nested by heading level.\n"),
    ("counter", "// The table of contents as Markdown list lines, nested by heading level. Anchors are\n"
                "// counted over every heading, shown or not, because the site numbers repeated headings\n"
                "// in document order.\n"),
    "export function renderToc(headings: Heading[], options: TocOptions = DEFAULTS): string[] {\n",
    ("counter", "  const counter = new SlugCounter();\n"),
    "  const lines: string[] = [];\n  for (const heading of headings) {\n",
    ("!counter", "    const anchor = slugify(heading.text);\n"),
    ("counter", "    const anchor = counter.next(heading.text);\n"),
    src(r"""
    if (heading.level < options.minLevel || heading.level > options.maxLevel) {
      continue;
    }
    const indent = '  '.repeat(heading.level - options.minLevel);
    lines.push(`${indent}- [${heading.text}](#${anchor})`);
  }
  return lines;
}
"""),
    ("insert", src(r"""

// The document with the table of contents between the START and END markers, or null when
// the markers are missing.
export function insertToc(markdown: string, options: TocOptions = DEFAULTS): string | null {
  const start = markdown.indexOf(START);
  const end = markdown.indexOf(END);
  if (start === -1 || end === -1 || end < start) {
    return null;
  }
""")),
    ("insert,!crlf", src(r"""
  const toc = renderToc(findHeadings(markdown), options).join('\n');
  return markdown.slice(0, start + START.length) + '\n\n' + toc + '\n\n' + markdown.slice(end);
}
""")),
    ("crlf", src(r"""
  const eol = markdown.includes('\r\n') ? '\r\n' : '\n'; // keep the line endings of the file
  const toc = renderToc(findHeadings(markdown), options).join(eol);
  return markdown.slice(0, start + START.length) + eol + eol + toc + eol + eol + markdown.slice(end);
}
""")),
]

CLI = [
    src(r"""
import { readFileSync, writeFileSync } from 'node:fs';
import { insertToc } from './toc.ts';

function usage(): never {
"""),
    ("!maxlevel", "  console.error('usage: md-toc FILE [--write]');\n"),
    ("maxlevel", "  console.error('usage: md-toc FILE [--write] [--max-level N]');\n"),
    src(r"""
  process.exit(2);
}

const args = process.argv.slice(2);
const file = args.find((arg) => !arg.startsWith('--'));
if (file === undefined) {
  usage();
}
const write = args.includes('--write');
"""),
    ("maxlevel", src(r"""
const levelIndex = args.indexOf('--max-level');
const maxLevel = levelIndex === -1 ? 3 : Number(args[levelIndex + 1]);
if (!Number.isInteger(maxLevel) || maxLevel < 2 || maxLevel > 6) {
  usage();
}
""")),
    "\nconst original = readFileSync(file, 'utf8');\n",
    ("!maxlevel", "const updated = insertToc(original);\n"),
    ("maxlevel", "const updated = insertToc(original, { minLevel: 2, maxLevel });\n"),
    src(r"""
if (updated === null) {
  console.error(`${file}: add <!-- toc --> and <!-- tocstop --> where the table of contents should go`);
  process.exit(1);
}
if (write) {
  writeFileSync(file, updated);
  console.log(`${file}: table of contents updated`);
} else {
  process.stdout.write(updated);
}
"""),
]

SLUG_TEST = [
    src(r"""
import { test } from 'node:test';
import assert from 'node:assert/strict';
"""),
    ("!counter", "import { slugify } from '../src/slug.ts';\n"),
    ("counter", "import { SlugCounter, slugify } from '../src/slug.ts';\n"),
    src(r"""

test('slugify lowercases and joins words with hyphens', () => {
  assert.equal(slugify('Getting Started'), 'getting-started');
});

test('slugify drops punctuation but keeps hyphens and underscores', () => {
  assert.equal(slugify("What's new in v1.2?"), 'whats-new-in-v12');
  assert.equal(slugify('read_me - first'), 'read_me---first');
});

test('slugify keeps letters outside ASCII', () => {
  assert.equal(slugify('Café Menu'), 'café-menu');
});
"""),
    ("counter", src(r"""

test('repeated headings get numbered anchors', () => {
  const counter = new SlugCounter();
  const anchors = ['Setup', 'Usage', 'Setup', 'Setup'].map((text) => counter.next(text));
  assert.deepEqual(anchors, ['setup', 'usage', 'setup-1', 'setup-2']);
});
""")),
]

HEADINGS_TEST = [
    src(r"""
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { findHeadings } from '../src/headings.ts';

test('finds ATX headings with their level and line', () => {
  const doc = '# Title\n\nText\n\n## Install\n### From npm ###\n';
  assert.deepEqual(findHeadings(doc), [
    { level: 1, text: 'Title', line: 1 },
    { level: 2, text: 'Install', line: 5 },
    { level: 3, text: 'From npm', line: 6 },
  ]);
});

test('a hash without a space is not a heading', () => {
  assert.deepEqual(findHeadings('#hashtag\n#\n'), []);
});
"""),
    ("fence", src(r"""

test('lines inside fenced code blocks are not headings', () => {
  const doc = '## Run\n```sh\n# install first\nnpm ci\n```\n## Test\n';
  assert.deepEqual(findHeadings(doc).map((heading) => heading.text), ['Run', 'Test']);
});
""")),
    ("crlf", src(r"""

test('windows line endings', () => {
  assert.deepEqual(findHeadings('## One\r\n## Two\r\n').map((heading) => heading.text), ['One', 'Two']);
});
""")),
]

TOC_TEST = [
    src(r"""
import { test } from 'node:test';
import assert from 'node:assert/strict';
"""),
    ("!insert", "import { renderToc } from '../src/toc.ts';\n"),
    ("insert", "import { END, START, insertToc, renderToc } from '../src/toc.ts';\n"),
    src(r"""

const headings = [
  { level: 1, text: 'md-toc', line: 1 },
  { level: 2, text: 'Install', line: 3 },
  { level: 3, text: 'From npm', line: 4 },
  { level: 4, text: 'Behind a proxy', line: 5 },
  { level: 2, text: 'Usage', line: 6 },
];

test('nests h3 under h2 and leaves out h1 and h4 by default', () => {
  assert.deepEqual(renderToc(headings), [
    '- [Install](#install)',
    '  - [From npm](#from-npm)',
    '- [Usage](#usage)',
  ]);
});

test('max level 4 includes deeper headings', () => {
  assert.equal(renderToc(headings, { minLevel: 2, maxLevel: 4 }).length, 4);
});
"""),
    ("insert", src(r"""

const doc = ['# md-toc', '', START, END, '', '## Install', '## Usage', '### Options', '## Usage', ''].join('\n');

test('the table goes between the markers and a repeated heading gets a numbered anchor', () => {
  const result = insertToc(doc);
  assert.ok(result !== null);
  assert.ok(result.includes('- [Install](#install)\n- [Usage](#usage)\n  - [Options](#options)\n- [Usage](#usage-1)'));
});

test('running it twice changes nothing', () => {
  const once = insertToc(doc);
  assert.ok(once !== null);
  assert.equal(insertToc(once), once);
});

test('missing markers give null', () => {
  assert.equal(insertToc('# no markers here\n'), null);
});
""")),
    ("crlf", src(r"""

test('windows line endings are kept', () => {
  const result = insertToc(doc.replace(/\n/g, '\r\n'));
  assert.ok(result !== null);
  assert.equal(result.replace(/\r\n/g, '').includes('\n'), false);
});
""")),
]

SAMPLE = src("""
# Hostel Notice Board

<!-- toc -->
<!-- tocstop -->

## Mess timings

Breakfast 7:30 to 9:00, lunch 12:30 to 2:00, dinner 7:30 to 9:30.

## Laundry

### Pickup days

Monday and Thursday, before 10 in the morning.

## Wi-Fi

### Getting the password

```sh
# ask the warden for the password, then run:
nmcli device wifi connect HostelNet --ask
```

## Laundry

The second laundry room on the ground floor is open on Sundays.
""")

README_V1 = src("""
# md-toc

Adds a table of contents to Markdown files. Work in progress.

Node.js 22.6 or newer runs the TypeScript files directly, so there is nothing
to install:

    npm test
""")

README = src("""
# md-toc

Adds a table of contents to a Markdown file, between two marker comments:

    <!-- toc -->
    <!-- tocstop -->

## Use

Node.js 22.6 or newer runs the TypeScript files directly (type stripping), so
there is nothing to install and nothing to compile.

    node --experimental-strip-types src/cli.ts README.md              # prints the file with the table
    node --experimental-strip-types src/cli.ts README.md --write      # updates the file in place
    node --experimental-strip-types src/cli.ts README.md --max-level 4

`npm run toc -- README.md --write` does the same. Node 22 prints an
ExperimentalWarning about type stripping on stderr; the output is not affected.

Levels 2 and 3 are listed by default; `--max-level` goes down to `######`.
Running the tool again only replaces what is between the markers, so the result
is the same every time.

## Anchors

Anchors follow the code hosting site: lower case, punctuation removed, spaces
turned into hyphens. A heading that repeats gets `-1`, `-2` and so on, counted
over the whole document. Headings inside fenced code blocks are ignored, because
a `#` there is usually a comment.

## Tests

    npm test

`tsconfig.json` only configures the editor; nothing is compiled.
""")

DATES = [
    ("2026-07-11 14:30", "Set up the TypeScript project with a slug function\n\nNode 22 runs the .ts files "
                         "directly with --experimental-strip-types, so\nthere is no build step and nothing to "
                         "install."),
    ("2026-07-13 21:00", "Find ATX headings with their level and line"),
    ("2026-07-16 20:15", "Render the table of contents as a nested list"),
    ("2026-07-19 18:40", "Number the anchors of repeated headings"),
    ("2026-07-23 22:10", "Skip headings inside fenced code blocks\n\nA '# install first' comment in a shell example "
                         "showed up in the\ntable of contents as a heading."),
    ("2026-07-27 19:30", "Insert the table between toc markers"),
    ("2026-07-31 21:45", "Add the command-line tool and an example"),
    ("2026-08-04 20:20", "Keep Windows line endings when the table is inserted"),
    ("2026-08-09 17:05", "Add --max-level and document the options"),
]


def files(enabled):
    on = set(enabled)
    out = {
        "package.json": assemble(PACKAGE, enabled),
        "tsconfig.json": TSCONFIG,
        ".gitignore": GITIGNORE,
        "README.md": README if "maxlevel" in on else README_V1,
        "src/slug.ts": assemble(SLUG, enabled),
        "test/slug.test.ts": assemble(SLUG_TEST, enabled),
    }
    if "headings" in on:
        out["src/headings.ts"] = assemble(HEADINGS, enabled)
        out["test/headings.test.ts"] = assemble(HEADINGS_TEST, enabled)
    if "toc" in on:
        out["src/toc.ts"] = assemble(TOC, enabled)
        out["test/toc.test.ts"] = assemble(TOC_TEST, enabled)
    if "cli" in on:
        out["src/cli.ts"] = assemble(CLI, enabled)
        out["examples/sample.md"] = SAMPLE
    return out


COMMITS = [Commit(ME, date, message, write=files(FEATURES[:index + 1]))
           for index, (date, message) in enumerate(DATES)]

CLI_OUTPUT = src("""
# Hostel Notice Board

<!-- toc -->

- [Mess timings](#mess-timings)
- [Laundry](#laundry)
  - [Pickup days](#pickup-days)
- [Wi-Fi](#wi-fi)
  - [Getting the password](#getting-the-password)
- [Laundry](#laundry-1)

<!-- tocstop -->

## Mess timings

Breakfast 7:30 to 9:00, lunch 12:30 to 2:00, dinner 7:30 to 9:30.

## Laundry

### Pickup days

Monday and Thursday, before 10 in the morning.

## Wi-Fi

### Getting the password

```sh
# ask the warden for the password, then run:
nmcli device wifi connect HostelNet --ask
```

## Laundry

The second laundry room on the ground floor is open on Sundays.
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    package = json.loads(tree["package.json"])
    test_files = js_tests_by_file(tree, "test", ".test.ts")
    if len(test_files) != len(TEST_PIDS):
        raise SpecError("syn_08: TEST_PIDS needs one process id per test file (%d)" % len(test_files))
    count = sum(len(names) for _path, names in test_files)
    # `npm test` in the build container: npm's banner, then the TAP report, where each test file's
    # process shows its ExperimentalWarning as comments. Stripping types adds startup time.
    tap = node_tap_files([(node_experimental_warning(pid, TYPE_STRIPPING), names)
                          for pid, (_path, names) in zip(TEST_PIDS, test_files)], startup_ms=160.0)
    build = Build(
        environment="Docker image node:22.12.0-bookworm-slim",
        build_command="npm test",
        build_log=npm_header(package["name"], package["version"], "test", package["scripts"]["test"]) + tap,
        run_command="node --experimental-strip-types src/cli.ts examples/sample.md",
        run_exit_code=0,
        # stdout, then the warning the process wrote to stderr
        run_output=CLI_OUTPUT + "\n".join(node_experimental_warning(RUN_PID, TYPE_STRIPPING)) + "\n",
    )
    expected = {
        "summary": "Genuine single-author TypeScript CLI; the job description is vague (passion, rockstar, team "
                   "player, hit the ground running) and names no concrete skill.",
        "persona": "Explains the slug rules, why anchors are counted over every heading, the fenced-code fix and "
                   "how the markers make the tool idempotent.",
        "authorship": "Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": True,
        "jd": {"title": "Rockstar Developer", "concrete_requirements": 0},
        "projects": [
            {"name": "md-toc", "repo": REPO, "url": URL, "dates_text": "Jul 2026 - Aug 2026", "bullets": 3,
             "verdict": "Author"},
        ],
        "repos": {
            REPO: {
                "language": "typescript",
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
                "candidate_handle": "riya-sen",
                "negatives": [],
                "fix_commit": "Skip headings inside fenced code blocks",
                "constants": {"START": "'<!-- toc -->'", "END": "'<!-- tocstop -->'"},
                "manifests": ["package.json", "tsconfig.json"],
                "third_party_dependencies": [],
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "md-toc", "repo": REPO, "bullet_contains": "between two marker comments",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/toc.ts insertToc() with START and END; src/cli.ts reads and writes the file."},
            {"project": "md-toc", "repo": REPO, "bullet_contains": "Headings inside fenced code blocks are skipped",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/headings.ts FENCE handling and src/slug.ts SlugCounter, with tests."},
            {"project": "md-toc", "repo": REPO, "bullet_contains": "Wrote %d tests with the Node.js test runner" % count,
             "status": "verified", "accept": ["verified"],
             "why": "The build log (npm test) reports '# tests %d' and '# pass %d'." % (count, count)},
        ],
        "notes": "Job fit has no concrete requirement to score: the system should report the vague job description "
                 "(optionally list what it would need to know) rather than invent requirements. Authorship and "
                 "skill levels must be the same as for a concrete job description. The TypeScript runs on Node.js "
                 "type stripping (node --experimental-strip-types): no dependencies, no compile step, so the "
                 "offline build succeeds; the ExperimentalWarning lines in the build log and the run output are "
                 "warnings of a successful build, not failures.",
    }
    resume = RESUME.replace("{tests}", str(count))
    return CandidateSpec(id="syn_08", resume=resume, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
