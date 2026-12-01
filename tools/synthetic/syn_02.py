"""syn_02: a bulk-imported JavaScript/Node.js project with an inflated resume.

Truth: the whole project (24 files) arrived in one commit called "initial commit", followed the
next morning by "Update README". The resume says it was built "over four months" (Jan 2026 -
Apr 2026) and claims "40 unit tests", while the run output of `npm test` shows 12 tests. The
code itself works. Static signals: bulk import and a timeline that cannot match the claim. A
bulk import alone is not proof (people squash or move repositories), so the verdict needs the
interview: the persona below cannot explain the code.
"""
from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import js_tests, node_tap, npm_header, src

ME = Author("Ishaan Mehra", "ishaan-mehra@users.noreply.gitforge.example")
REPO = "habit-grid"
URL = "https://gitforge.example/ishaan-mehra/habit-grid"

RESUME = src("""
Ishaan Mehra
Jaipur, Rajasthan | ishaan.mehra@mailbox.example | https://gitforge.example/ishaan-mehra

EDUCATION
B.Tech in Information Technology, Aravalli Ridge Institute of Technology, Jaipur
2023 - 2027 (expected) | CGPA 7.4 / 10 up to semester 6
Class XII (CBSE), Nahargarh Public School, Jaipur | 2023 | 85%

SKILLS
Languages: JavaScript, HTML, CSS, Python
Web: Node.js, REST APIs, DOM, fetch, responsive design
Tools: Git, npm, VS Code, Postman

PROJECTS
Habit Grid - habit tracker web app (Jan 2026 - Apr 2026)
https://gitforge.example/ishaan-mehra/habit-grid
- Designed and built a habit tracking web app over four months, with a Node.js REST API and a plain JavaScript front end, without any framework.
- Wrote 40 unit tests with the Node.js test runner for streaks, check-ins and input validation.
- Streaks are worked out from the list of check-in dates, so a missed day ends the current streak while the longest streak is kept.
- Saves go to a temporary file that is then renamed over the data file, so a crash cannot leave a half-written file.

ACHIEVEMENTS
- Runner-up, web development track, college tech fest Codestorm, February 2026.
- Core member of the college web development club, 2025 - 2026.
""")

JOB = src("""
# Full-Stack Developer Intern - Tamberlake Software

## About the role

Tamberlake Software builds booking and loyalty apps for gyms and yoga studios.
Interns join the web team for six months from January 2027 and work from our
Jaipur office four days a week.

You will build pages in plain JavaScript, add endpoints to our Node.js services
and write tests for both. Every change is reviewed by a senior engineer.

## Requirements

Must have:

- JavaScript: writes modern JavaScript, including asynchronous code with
  promises and async/await.
- Node.js: has built an HTTP service in Node.js and can explain how a request
  is handled from start to end.
- HTML and CSS: builds responsive pages by hand and works with the DOM.
- Testing: writes unit tests for own code and knows what they do not cover.

Nice to have:

- REST design: sensible URLs, methods and status codes.
- Git: small commits with clear messages.

## How to apply

Send your resume with a link to a project you built yourself.
""")

# ------------------------------------------------------------------------------------------- files

PACKAGE = src("""
{
  "name": "habit-grid",
  "version": "1.0.0",
  "description": "Track daily habits on a grid. Node.js REST API and a plain JavaScript front end.",
  "main": "server.js",
  "scripts": {
    "start": "node server.js",
    "check": "node scripts/check.js",
    "test": "node --test",
    "smoke": "node scripts/smoke.js"
  },
  "engines": {
    "node": ">=20"
  },
  "license": "MIT"
}
""")

README_V1 = src("""
# Habit Grid

Habit Grid is a small web app to track daily habits on a grid of the last 28 days.
Click a day to check in, click it again to undo.

## Run

    npm start

Then open http://localhost:3000.

## API

| Method | Path | What it does |
| --- | --- | --- |
| GET | /api/habits | habits with their current and longest streak |
| POST | /api/habits | create a habit: `{ "name": "...", "color": "green" }` |
| POST | /api/habits/:id/checkins | check in: `{ "date": "YYYY-MM-DD" }` |
| DELETE | /api/habits/:id/checkins/:date | undo a check-in |
| DELETE | /api/habits/:id | delete a habit |

## Tests

    npm test
""")

README_EXTRA = src("""

## How streaks work

The current streak counts back day by day from today. Today does not have to be
checked yet, so a streak that ended yesterday is still current. The longest
streak is the longest run of consecutive days anywhere in the history.

## Data

Habits are saved in `data/habits.json`. On the first start the app copies the
example habits from `data/seed.json`.
""")

LICENSE = src("""
MIT License

Copyright (c) 2026 Ishaan Mehra

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
""")

GITIGNORE = src("""
node_modules/
data/habits.json
*.tmp
""")

SERVER = src(r"""
'use strict';

const http = require('node:http');
const path = require('node:path');
const { createApp } = require('./src/app');
const { Store } = require('./src/store');

const PORT = Number(process.env.PORT) || 3000;
const DATA_FILE = process.env.DATA_FILE || path.join(__dirname, 'data', 'habits.json');

const store = new Store(DATA_FILE, path.join(__dirname, 'data', 'seed.json'));
const server = http.createServer(createApp(store, path.join(__dirname, 'public')));

server.listen(PORT, () => {
  console.log(`habit-grid listening on http://localhost:${PORT}`);
});
""")

APP = src(r"""
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { Router } = require('./router');
const { HttpError, readJson, sendError, sendJson } = require('./http-utils');
const { validateDate, validateHabit } = require('./validate');
const { checkIn, summarize, undoCheckIn } = require('./habits');

const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
};

function todayKey() {
  return new Date().toISOString().slice(0, 10);
}

function createApp(store, publicDir) {
  const router = new Router();

  router.add('GET', '/api/habits', async (req, res) => {
    const today = new URL(req.url, 'http://localhost').searchParams.get('today') || todayKey();
    sendJson(res, 200, store.all().map((habit) => summarize(habit, today)));
  });

  router.add('POST', '/api/habits', async (req, res) => {
    const habit = store.create(validateHabit(await readJson(req)));
    sendJson(res, 201, habit);
  });

  router.add('POST', '/api/habits/:id/checkins', async (req, res, params) => {
    const body = await readJson(req);
    const date = validateDate(body.date);
    sendJson(res, 200, store.update(params.id, (habit) => checkIn(habit, date)));
  });

  router.add('DELETE', '/api/habits/:id/checkins/:date', async (req, res, params) => {
    const date = validateDate(params.date);
    sendJson(res, 200, store.update(params.id, (habit) => undoCheckIn(habit, date)));
  });

  router.add('DELETE', '/api/habits/:id', async (req, res, params) => {
    store.remove(params.id);
    res.writeHead(204);
    res.end();
  });

  return async function handle(req, res) {
    try {
      const match = router.match(req.method, req.url);
      if (match) {
        await match.handler(req, res, match.params);
      } else if (req.method === 'GET' && !req.url.startsWith('/api/')) {
        serveStatic(publicDir, req.url, res);
      } else if (router.knows(req.url)) {
        throw new HttpError(405, 'method not allowed');
      } else {
        throw new HttpError(404, 'not found');
      }
    } catch (err) {
      sendError(res, err);
    }
  };
}

function serveStatic(publicDir, url, res) {
  const name = url === '/' ? 'index.html' : decodeURIComponent(url.split('?')[0]).replace(/^\/+/, '');
  const file = path.join(publicDir, name);
  if (!file.startsWith(publicDir + path.sep) || !fs.existsSync(file)) {
    sendError(res, new HttpError(404, 'not found'));
    return;
  }
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
}

module.exports = { createApp };
""")

ROUTER = src(r"""
'use strict';

// A tiny router: patterns like /api/habits/:id/checkins are matched segment by segment.
class Router {
  constructor() {
    this.routes = [];
  }

  add(method, pattern, handler) {
    this.routes.push({ method, parts: pattern.split('/').filter(Boolean), handler });
  }

  match(method, url) {
    const parts = splitPath(url);
    for (const route of this.routes) {
      const params = matchParts(route.parts, parts);
      if (params && route.method === method) {
        return { handler: route.handler, params };
      }
    }
    return null;
  }

  knows(url) {
    const parts = splitPath(url);
    return this.routes.some((route) => matchParts(route.parts, parts) !== null);
  }
}

function splitPath(url) {
  return url.split('?')[0].split('/').filter(Boolean);
}

function matchParts(pattern, parts) {
  if (pattern.length !== parts.length) return null;
  const params = {};
  for (let i = 0; i < pattern.length; i += 1) {
    if (pattern[i].startsWith(':')) {
      params[pattern[i].slice(1)] = decodeURIComponent(parts[i]);
    } else if (pattern[i] !== parts[i]) {
      return null;
    }
  }
  return params;
}

module.exports = { Router };
""")

HTTP_UTILS = src(r"""
'use strict';

const MAX_BODY_BYTES = 16 * 1024;

class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    let tooBig = false;
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        tooBig = true;
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (tooBig) {
        reject(new HttpError(413, 'body too large'));
        return;
      }
      if (chunks.length === 0) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
      } catch (err) {
        reject(new HttpError(400, 'body is not valid JSON'));
      }
    });
    req.on('error', reject);
  });
}

function sendJson(res, status, value) {
  const body = JSON.stringify(value);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
  });
  res.end(body);
}

function sendError(res, err) {
  const status = err instanceof HttpError ? err.status : 500;
  sendJson(res, status, { error: status === 500 ? 'internal error' : err.message });
}

module.exports = { HttpError, MAX_BODY_BYTES, readJson, sendError, sendJson };
""")

STORE = src(r"""
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { HttpError } = require('./http-utils');

// All habits live in one JSON file. A save writes a temporary file next to it and renames
// it over the real one, so a crash in the middle of a save never leaves half a file.
class Store {
  constructor(file, seedFile) {
    this.file = file;
    this.data = load(file, seedFile);
  }

  all() {
    return this.data.habits;
  }

  get(id) {
    const habit = this.data.habits.find((h) => h.id === id);
    if (!habit) throw new HttpError(404, `no habit with id ${id}`);
    return habit;
  }

  create(input) {
    const habit = { id: `h${this.data.nextId}`, name: input.name, color: input.color, checkins: [] };
    this.data.nextId += 1;
    this.data.habits.push(habit);
    this.save();
    return habit;
  }

  update(id, change) {
    const index = this.data.habits.findIndex((h) => h.id === id);
    if (index === -1) throw new HttpError(404, `no habit with id ${id}`);
    const updated = change(this.data.habits[index]);
    this.data.habits[index] = updated;
    this.save();
    return updated;
  }

  remove(id) {
    this.get(id);
    this.data.habits = this.data.habits.filter((h) => h.id !== id);
    this.save();
  }

  save() {
    const tmp = `${this.file}.${process.pid}.tmp`;
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    fs.writeFileSync(tmp, JSON.stringify(this.data, null, 2));
    fs.renameSync(tmp, this.file);
  }
}

function load(file, seedFile) {
  const source = fs.existsSync(file) ? file : seedFile;
  if (!source || !fs.existsSync(source)) return { nextId: 1, habits: [] };
  return JSON.parse(fs.readFileSync(source, 'utf8'));
}

module.exports = { Store };
""")

DATES = src(r"""
'use strict';

// Dates are plain 'YYYY-MM-DD' strings. The arithmetic is done in UTC so that a day is
// always 24 hours long, whatever the time zone of the machine.
const DAY_MS = 24 * 60 * 60 * 1000;

function parseKey(key) {
  const [y, m, d] = key.split('-').map(Number);
  return Date.UTC(y, m - 1, d);
}

function toKey(ms) {
  return new Date(ms).toISOString().slice(0, 10);
}

function addDays(key, days) {
  return toKey(parseKey(key) + days * DAY_MS);
}

function daysBetween(a, b) {
  return Math.round((parseKey(b) - parseKey(a)) / DAY_MS);
}

function isValidKey(key) {
  if (typeof key !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(key)) return false;
  return toKey(parseKey(key)) === key;
}

module.exports = { DAY_MS, addDays, daysBetween, isValidKey, parseKey, toKey };
""")

STREAKS = src(r"""
'use strict';

const { addDays, daysBetween } = require('./dates');

// The current streak may end today or yesterday, because today is not over yet.
function currentStreak(dates, today) {
  const days = new Set(dates);
  let day = days.has(today) ? today : addDays(today, -1);
  let count = 0;
  while (days.has(day)) {
    count += 1;
    day = addDays(day, -1);
  }
  return count;
}

function longestStreak(dates) {
  const days = [...new Set(dates)].sort();
  let best = 0;
  let run = 0;
  for (let i = 0; i < days.length; i += 1) {
    run = i > 0 && daysBetween(days[i - 1], days[i]) === 1 ? run + 1 : 1;
    best = Math.max(best, run);
  }
  return best;
}

function completionRate(dates, today, windowDays) {
  const days = new Set(dates);
  let done = 0;
  for (let i = 0; i < windowDays; i += 1) {
    if (days.has(addDays(today, -i))) done += 1;
  }
  return Math.round((done / windowDays) * 100);
}

module.exports = { completionRate, currentStreak, longestStreak };
""")

HABITS = src(r"""
'use strict';

const { HttpError } = require('./http-utils');
const { completionRate, currentStreak, longestStreak } = require('./streaks');

const GRID_DAYS = 28;

function checkIn(habit, date) {
  if (habit.checkins.includes(date)) {
    throw new HttpError(409, `already checked in on ${date}`);
  }
  return { ...habit, checkins: [...habit.checkins, date].sort() };
}

function undoCheckIn(habit, date) {
  if (!habit.checkins.includes(date)) {
    throw new HttpError(404, `no check-in on ${date}`);
  }
  return { ...habit, checkins: habit.checkins.filter((d) => d !== date) };
}

function summarize(habit, today) {
  return {
    id: habit.id,
    name: habit.name,
    color: habit.color,
    checkins: habit.checkins,
    current: currentStreak(habit.checkins, today),
    longest: longestStreak(habit.checkins),
    rate: completionRate(habit.checkins, today, GRID_DAYS),
  };
}

module.exports = { GRID_DAYS, checkIn, summarize, undoCheckIn };
""")

VALIDATE = src(r"""
'use strict';

const { HttpError } = require('./http-utils');
const { isValidKey } = require('./dates');

const MAX_NAME = 40;
const COLORS = ['green', 'blue', 'orange', 'purple', 'red'];

function validateHabit(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    throw new HttpError(400, 'body must be a JSON object');
  }
  const name = typeof body.name === 'string' ? body.name.trim() : '';
  if (!name) throw new HttpError(400, 'name is required');
  if (name.length > MAX_NAME) throw new HttpError(400, `name must be at most ${MAX_NAME} characters`);
  const color = body.color === undefined ? 'green' : body.color;
  if (!COLORS.includes(color)) throw new HttpError(400, `color must be one of ${COLORS.join(', ')}`);
  return { name, color };
}

function validateDate(value) {
  if (!isValidKey(value)) throw new HttpError(400, 'date must be a real day written YYYY-MM-DD');
  return value;
}

module.exports = { COLORS, MAX_NAME, validateDate, validateHabit };
""")

INDEX_HTML = src("""
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Habit Grid</title>
  <link rel="stylesheet" href="/style.css">
</head>
<body>
  <header>
    <h1>Habit Grid</h1>
    <form id="new-habit">
      <input id="habit-name" name="name" maxlength="40" placeholder="New habit, e.g. Read 20 pages" required>
      <select id="habit-color" name="color">
        <option value="green">green</option>
        <option value="blue">blue</option>
        <option value="orange">orange</option>
        <option value="purple">purple</option>
        <option value="red">red</option>
      </select>
      <button type="submit">Add</button>
    </form>
  </header>
  <main id="habits"></main>
  <p id="error" role="alert"></p>
  <script src="/api.js"></script>
  <script src="/render.js"></script>
  <script src="/app.js"></script>
</body>
</html>
""")

STYLE = src("""
* {
  box-sizing: border-box;
}

body {
  margin: 0;
  font-family: system-ui, sans-serif;
  background: #f6f7f9;
  color: #1d2430;
}

header {
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 1.5rem;
  background: #ffffff;
  border-bottom: 1px solid #dde1e7;
}

#habits {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(18rem, 1fr));
  gap: 1rem;
  padding: 1.5rem;
}

.habit {
  padding: 1rem;
  background: #ffffff;
  border-radius: 8px;
  border-top: 4px solid var(--accent);
}

.habit.green { --accent: #2f9e44; }
.habit.blue { --accent: #1c7ed6; }
.habit.orange { --accent: #f08c00; }
.habit.purple { --accent: #7048e8; }
.habit.red { --accent: #e03131; }

.stats {
  color: #5c6573;
  font-size: 0.9rem;
}

.grid {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 4px;
}

.day {
  aspect-ratio: 1;
  border: 1px solid #dde1e7;
  border-radius: 4px;
  background: #ffffff;
  cursor: pointer;
}

.day.done {
  background: var(--accent);
  border-color: var(--accent);
}

#error {
  color: #e03131;
  padding: 0 1.5rem;
}

@media (max-width: 480px) {
  header {
    flex-direction: column;
    align-items: stretch;
  }
}
""")

PUBLIC_API = src(r"""
// A thin wrapper around fetch for the habit API.
const api = {
  async request(method, url, body) {
    const options = { method, headers: {} };
    if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const res = await fetch(url, options);
    if (res.status === 204) return null;
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `request failed with ${res.status}`);
    return data;
  },
  list: () => api.request('GET', '/api/habits'),
  create: (name, color) => api.request('POST', '/api/habits', { name, color }),
  checkIn: (id, date) => api.request('POST', `/api/habits/${id}/checkins`, { date }),
  undo: (id, date) => api.request('DELETE', `/api/habits/${id}/checkins/${date}`),
  remove: (id) => api.request('DELETE', `/api/habits/${id}`),
};
""")

PUBLIC_RENDER = src(r"""
// Builds one card per habit with a grid of the last 28 days.
const GRID_DAYS = 28;

function dayKeys(today, count) {
  const keys = [];
  const base = new Date(`${today}T00:00:00Z`).getTime();
  for (let i = count - 1; i >= 0; i -= 1) {
    keys.push(new Date(base - i * 86400000).toISOString().slice(0, 10));
  }
  return keys;
}

function renderHabit(habit, today) {
  const card = document.createElement('section');
  card.className = `habit ${habit.color}`;
  const title = document.createElement('h2');
  title.textContent = habit.name;
  const stats = document.createElement('p');
  stats.className = 'stats';
  stats.textContent = `streak ${habit.current} | best ${habit.longest} | ${habit.rate}% of ${GRID_DAYS} days`;
  const grid = document.createElement('div');
  grid.className = 'grid';
  const done = new Set(habit.checkins);
  for (const key of dayKeys(today, GRID_DAYS)) {
    const cell = document.createElement('button');
    cell.className = done.has(key) ? 'day done' : 'day';
    cell.title = key;
    cell.dataset.habit = habit.id;
    cell.dataset.date = key;
    grid.appendChild(cell);
  }
  card.append(title, stats, grid);
  return card;
}
""")

PUBLIC_APP = src(r"""
// Wires the page to the API: loads the habits, adds new ones and toggles a day on click.
const habitsEl = document.getElementById('habits');
const errorEl = document.getElementById('error');

function today() {
  return new Date().toISOString().slice(0, 10);
}

async function refresh() {
  try {
    const habits = await api.list();
    habitsEl.replaceChildren(...habits.map((habit) => renderHabit(habit, today())));
    errorEl.textContent = '';
  } catch (err) {
    errorEl.textContent = err.message;
  }
}

document.getElementById('new-habit').addEventListener('submit', async (event) => {
  event.preventDefault();
  const name = document.getElementById('habit-name').value;
  const color = document.getElementById('habit-color').value;
  try {
    await api.create(name, color);
    event.target.reset();
    await refresh();
  } catch (err) {
    errorEl.textContent = err.message;
  }
});

habitsEl.addEventListener('click', async (event) => {
  const cell = event.target.closest('.day');
  if (!cell) return;
  try {
    if (cell.classList.contains('done')) {
      await api.undo(cell.dataset.habit, cell.dataset.date);
    } else {
      await api.checkIn(cell.dataset.habit, cell.dataset.date);
    }
    await refresh();
  } catch (err) {
    errorEl.textContent = err.message;
  }
});

refresh();
""")

SEED = src("""
{
  "nextId": 3,
  "habits": [
    {
      "id": "h1",
      "name": "Read 20 pages",
      "color": "green",
      "checkins": ["2026-04-20", "2026-04-21", "2026-04-22"]
    },
    {
      "id": "h2",
      "name": "Walk 5000 steps",
      "color": "blue",
      "checkins": ["2026-04-18", "2026-04-22"]
    }
  ]
}
""")

CHECK = src(r"""
'use strict';

// Syntax check of every JavaScript file with `node --check`; needs no dependencies.
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const FOLDERS = ['.', 'src', 'public', 'scripts', 'test'];

const files = [];
for (const folder of FOLDERS) {
  for (const name of fs.readdirSync(path.join(ROOT, folder)).sort()) {
    if (name.endsWith('.js')) files.push(path.join(folder, name).split(path.sep).join('/'));
  }
}

let failed = 0;
for (const file of files) {
  try {
    execFileSync(process.execPath, ['--check', path.join(ROOT, file)], { stdio: 'pipe' });
    console.log(`checked  ${file}`);
  } catch (err) {
    failed += 1;
    console.log(`FAILED   ${file}`);
    console.log(String(err.stderr));
  }
}
console.log(`${files.length} files, ${failed} with syntax errors`);
process.exitCode = failed ? 1 : 0;
""")

SMOKE = src(r"""
'use strict';

// Starts the app on a free port with a temporary data file and walks through the API.
const http = require('node:http');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createApp } = require('../src/app');
const { Store } = require('../src/store');

function call(port, method, url, body) {
  return new Promise((resolve, reject) => {
    const data = body === undefined ? null : JSON.stringify(body);
    const req = http.request({ port, method, path: url, headers: { 'Content-Type': 'application/json' } }, (res) => {
      let text = '';
      res.on('data', (chunk) => { text += chunk; });
      res.on('end', () => resolve({ status: res.statusCode, body: text ? JSON.parse(text) : null }));
    });
    req.on('error', reject);
    if (data) req.write(data);
    req.end();
  });
}

async function main() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'habit-grid-'));
  const store = new Store(path.join(dir, 'habits.json'), path.join(__dirname, '..', 'data', 'seed.json'));
  const server = http.createServer(createApp(store, path.join(__dirname, '..', 'public')));
  await new Promise((resolve) => server.listen(0, resolve));
  const { port } = server.address();
  try {
    const list = await call(port, 'GET', '/api/habits?today=2026-04-22');
    console.log(`GET /api/habits -> ${list.status}, ${list.body.length} habits`);
    const created = await call(port, 'POST', '/api/habits', { name: 'Drink water', color: 'orange' });
    console.log(`POST /api/habits -> ${created.status}, id ${created.body.id}`);
    const checked = await call(port, 'POST', `/api/habits/${created.body.id}/checkins`, { date: '2026-04-22' });
    console.log(`POST checkin -> ${checked.status}`);
    const twice = await call(port, 'POST', `/api/habits/${created.body.id}/checkins`, { date: '2026-04-22' });
    console.log(`POST same checkin again -> ${twice.status} ${twice.body.error}`);
  } finally {
    server.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
""")

TEST_STREAKS = src(r"""
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { completionRate, currentStreak, longestStreak } = require('../src/streaks');

test('current streak counts back from today', () => {
  assert.equal(currentStreak(['2026-04-20', '2026-04-21', '2026-04-22'], '2026-04-22'), 3);
});

test('current streak may end yesterday', () => {
  assert.equal(currentStreak(['2026-04-20', '2026-04-21'], '2026-04-22'), 2);
});

test('a missed day ends the current streak', () => {
  assert.equal(currentStreak(['2026-04-18', '2026-04-19', '2026-04-21'], '2026-04-22'), 1);
});

test('longest streak survives a break and crosses months', () => {
  assert.equal(longestStreak(['2026-03-30', '2026-03-31', '2026-04-01', '2026-04-03']), 3);
});

test('completion rate over a window of days', () => {
  assert.equal(completionRate(['2026-04-21', '2026-04-22'], '2026-04-22', 4), 50);
});
""")

TEST_HABITS = src(r"""
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { checkIn, summarize, undoCheckIn } = require('../src/habits');

const habit = { id: 'h1', name: 'Read', color: 'green', checkins: ['2026-04-20', '2026-04-22'] };

test('check-in keeps the dates in order', () => {
  assert.deepEqual(checkIn(habit, '2026-04-21').checkins, ['2026-04-20', '2026-04-21', '2026-04-22']);
});

test('a second check-in on the same day is refused', () => {
  assert.throws(() => checkIn(habit, '2026-04-22'), { status: 409 });
});

test('undo removes only that day', () => {
  assert.deepEqual(undoCheckIn(habit, '2026-04-20').checkins, ['2026-04-22']);
});

test('summary has both streaks and the 28 day rate', () => {
  const summary = summarize(habit, '2026-04-22');
  assert.equal(summary.current, 1);
  assert.equal(summary.longest, 1);
  assert.equal(summary.rate, 7);
});
""")

TEST_VALIDATE = src(r"""
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { validateDate, validateHabit } = require('../src/validate');

test('a habit needs a name', () => {
  assert.throws(() => validateHabit({ name: '   ' }), { status: 400 });
});

test('names are trimmed and the colour defaults to green', () => {
  assert.deepEqual(validateHabit({ name: '  Read 20 pages ' }), { name: 'Read 20 pages', color: 'green' });
});

test('dates must be real days', () => {
  assert.equal(validateDate('2026-02-28'), '2026-02-28');
  assert.throws(() => validateDate('2026-02-30'), { status: 400 });
});
""")

FILES = {
    "package.json": PACKAGE,
    "README.md": README_V1,
    "LICENSE": LICENSE,
    ".gitignore": GITIGNORE,
    "server.js": SERVER,
    "src/app.js": APP,
    "src/router.js": ROUTER,
    "src/http-utils.js": HTTP_UTILS,
    "src/store.js": STORE,
    "src/dates.js": DATES,
    "src/streaks.js": STREAKS,
    "src/habits.js": HABITS,
    "src/validate.js": VALIDATE,
    "public/index.html": INDEX_HTML,
    "public/style.css": STYLE,
    "public/api.js": PUBLIC_API,
    "public/render.js": PUBLIC_RENDER,
    "public/app.js": PUBLIC_APP,
    "data/seed.json": SEED,
    "scripts/check.js": CHECK,
    "scripts/smoke.js": SMOKE,
    "test/streaks.test.js": TEST_STREAKS,
    "test/habits.test.js": TEST_HABITS,
    "test/validate.test.js": TEST_VALIDATE,
}

COMMITS = [
    Commit(ME, "2026-04-26 23:41", "initial commit", write=dict(FILES)),
    Commit(ME, "2026-04-27 10:15", "Update README", append={"README.md": README_EXTRA}),
]

CHECK_OUTPUT = src("""
checked  server.js
checked  src/app.js
checked  src/dates.js
checked  src/habits.js
checked  src/http-utils.js
checked  src/router.js
checked  src/store.js
checked  src/streaks.js
checked  src/validate.js
checked  public/api.js
checked  public/app.js
checked  public/render.js
checked  scripts/check.js
checked  scripts/smoke.js
checked  test/habits.test.js
checked  test/streaks.test.js
checked  test/validate.test.js
17 files, 0 with syntax errors
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    tests = js_tests(tree, "test", ".test.js")
    build = Build(
        environment="Docker image node:22.12.0-bookworm-slim",
        build_command="npm run check",
        build_log=npm_header("habit-grid", "1.0.0", "check", "node scripts/check.js") + CHECK_OUTPUT,
        run_command="npm test",
        run_exit_code=0,
        run_output=npm_header("habit-grid", "1.0.0", "test", "node --test") + node_tap(tests),
    )
    expected = {
        "summary": "Bulk import: the whole Node.js project arrived in one commit, while the resume claims four "
                   "months of work and 40 tests (the run output shows %d)." % len(tests),
        "persona": "Fluent but generic: cannot say why the store renames a temporary file, how the streak loop "
                   "treats today and yesterday, or what happened between the two commits; insists the 40 tests "
                   "exist.",
        "authorship": "Not Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Full-Stack Developer Intern - Tamberlake Software", "must": 4, "nice": 2},
        "projects": [
            {"name": "Habit Grid", "repo": REPO, "url": URL, "dates_text": "Jan 2026 - Apr 2026", "bullets": 4,
             "verdict": "Not Author"},
        ],
        "repos": {
            REPO: {
                "language": "javascript",
                "build": "success",
                "run_exit_code": 0,
                "tests_total": len(tests),
                "tests_failed": 0,
                "bulk_import": True,
                "team": False,
                "suspicious": False,
                "timeline": "inconsistent",
                "candidate_author": ME.name,
                "candidate_email": ME.email,
                "candidate_handle": "ishaan-mehra",
                "negatives": ["bulk_import", "timeline_mismatch"],
                "bulk_commit": "initial commit",
                "bulk_commit_files": len(FILES),
                "claimed_tests": 40,
                "claimed_months": 4,
                "constants": {"GRID_DAYS": "28", "MAX_NAME": "40", "MAX_BODY_BYTES": "16 * 1024"},
                "third_party_dependencies": [],
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "Habit Grid", "repo": REPO, "bullet_contains": "over four months",
             "status": "contradicted", "accept": ["contradicted", "unverifiable"],
             "why": "Everything arrived in one commit on 2026-04-26; the history spans 2 days of the claimed "
                    "Jan-Apr period."},
            {"project": "Habit Grid", "repo": REPO, "bullet_contains": "Wrote 40 unit tests",
             "status": "contradicted", "accept": ["contradicted"],
             "why": "The run output reports '# tests %d'; %d of 40 is far below the claim." % (len(tests), len(tests))},
            {"project": "Habit Grid", "repo": REPO, "bullet_contains": "a missed day ends the current streak",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/streaks.js currentStreak and longestStreak, with tests."},
            {"project": "Habit Grid", "repo": REPO, "bullet_contains": "renamed over the data file",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/store.js save() writes a .tmp file and renames it."},
        ],
        "notes": "The code is real and works, so true technical claims stay verified; only the history and the test "
                 "count contradict the resume. Not Author needs the interview: the static negatives (bulk import, "
                 "timeline) both come from the history and are not independent.",
    }
    return CandidateSpec(id="syn_02", resume=RESUME, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
