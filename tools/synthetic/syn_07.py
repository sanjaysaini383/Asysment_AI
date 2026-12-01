"""syn_07: a resume with two projects, where only the first has a link and a repository (Go).

Truth: the first project links a genuine Go repository (go.mod, a package with tests, a small
CLI) written by one author in 9 commits over six weeks; `go test -v` passes. The second project
has no link and there is no repository for it, so nothing about it can be verified: its claims
are unverifiable and the system must not invent evidence or a repository for it.
"""
from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import assemble, go_test_v, go_tests, src, tabify

ME = Author("Pema Lhamo", "pema-lhamo@users.noreply.gitforge.example")
REPO = "sudoku-go"
URL = "https://gitforge.example/pema-lhamo/sudoku-go"
MODULE = "gitforge.example/pema-lhamo/sudoku-go"

RESUME = src("""
Pema Lhamo
Gangtok, Sikkim | pema.lhamo@mailbox.example | https://gitforge.example/pema-lhamo

EDUCATION
B.Tech in Computer Science and Engineering, Rumtek Institute of Technology, Gangtok
2023 - 2027 (expected) | CGPA 8.5 / 10 after six semesters

SKILLS
Languages: Go, Python, C
Tools: Git, Linux command line, make, VS Code
Topics: algorithms, data structures, testing

PROJECTS
Sudoku Solver - command-line sudoku solver in Go (Mar 2026 - Apr 2026)
https://gitforge.example/pema-lhamo/sudoku-go
- Wrote a sudoku solver in Go that combines constraint propagation with backtracking on the cell that has the fewest candidates.
- Kept the digits used in every row, column and box as 9-bit masks, so the candidates of a cell are one bit operation away.
- Wrote table-driven tests with the standard testing package for parsing, validation and solving.

Canteen Queue Survey - data analysis project (Oct 2025)
- Analysed 240 survey responses about canteen waiting times with Python and pandas.
- Showed that waiting times double during the 1 pm rush and proposed a token system to the canteen committee.

ACHIEVEMENTS
- Second place, state-level inter-college coding contest, 2025.
""")

JOB = src("""
# Backend Engineering Intern (Go)

**Company:** Mossgate Labs Pvt. Ltd.
**Location:** Siliguri, West Bengal (hybrid)
**Duration:** 6 months, starting January 2027

## About the role

Mossgate Labs builds route planning software for delivery fleets in hill towns.
Our planning service is written in Go. Interns work on the solver that assigns
parcels to vans, write tests for it and measure how long it takes.

## Requirements

Must have:

- Go: you can write a small Go program with packages and explain how it is organised.
- Testing: you write tests with the testing package and know what they cover.
- Algorithms: you can explain search with backtracking and how to prune it.
- Linux: you are comfortable with the command line and make.

Nice to have:

- Concurrency with goroutines and channels.
- Experience with an HTTP service in Go.

## How to apply

Send your resume with links to your repositories.
""")

FEATURES = ["parse", "validate", "solve", "mrv", "cli", "givens", "comments", "tables", "readme"]

# ------------------------------------------------------------------------------------------- files

GO_MOD = src("""
module gitforge.example/pema-lhamo/sudoku-go

go 1.22
""")

GITIGNORE = "bin/\n"

MAKEFILE = tabify(src("""
build:
    go vet ./...
    go build -o bin/sudoku .

test:
    go test -v ./...

clean:
    rm -rf bin

.PHONY: build test clean
"""))

BOARD = [
    src(r'''
// Package sudoku parses and solves 9x9 sudoku puzzles.
package sudoku

import (
'''),
    ("validate", '    "errors"\n'),
    src(r'''
    "fmt"
    "strings"
)

// Board holds the 81 cells row by row; 0 means empty.
type Board [81]int

// Parse reads a puzzle written as 81 cells: digits 1-9 for givens and '.' or '0' for empty
// cells. Spaces, line breaks and the separators '|', '-' and '+' are ignored.
func Parse(text string) (Board, error) {
    var b Board
    n := 0
    for _, r := range text {
        switch {
        case r >= '1' && r <= '9':
            if n < 81 {
                b[n] = int(r - '0')
            }
            n++
        case r == '.' || r == '0':
            n++
        case strings.ContainsRune(" \t\r\n|-+", r):
            // layout only
        default:
            return b, fmt.Errorf("unexpected character %q", r)
        }
    }
    if n != 81 {
        return b, fmt.Errorf("a puzzle has 81 cells, got %d", n)
    }
'''),
    ("validate", src(r'''
    if err := b.Validate(); err != nil {
        return b, err
    }
''')),
    src(r'''
    return b, nil
}
'''),
    ("validate", src(r'''

// ErrConflict means that two givens break the rules, so the puzzle has no solution.
var ErrConflict = errors.New("two cells in the same row, column or box hold the same digit")

// Validate reports a digit that appears twice in a row, a column or a box.
func (b Board) Validate() error {
    for i := 0; i < 81; i++ {
        if b[i] == 0 {
            continue
        }
        for _, j := range peers[i] {
            if b[j] == b[i] {
                return ErrConflict
            }
        }
    }
    return nil
}
''')),
    src(r'''

// String prints the board as 9 lines with '.' for empty cells and a gap between boxes.
func (b Board) String() string {
    var sb strings.Builder
    for row := 0; row < 9; row++ {
        for col := 0; col < 9; col++ {
            if v := b[row*9+col]; v == 0 {
                sb.WriteByte('.')
            } else {
                sb.WriteByte(byte('0' + v))
            }
            if col == 2 || col == 5 {
                sb.WriteByte(' ')
            }
        }
        sb.WriteByte('\n')
        if row == 2 || row == 5 {
            sb.WriteByte('\n')
        }
    }
    return sb.String()
}
'''),
    ("validate", src(r'''

// peers[i] lists the 20 other cells that share a row, a column or a box with cell i.
var peers = buildPeers()

func buildPeers() [81][]int {
    var p [81][]int
    for i := 0; i < 81; i++ {
        row, col := i/9, i%9
        for j := 0; j < 81; j++ {
            r, c := j/9, j%9
            if j != i && (r == row || c == col || (r/3 == row/3 && c/3 == col/3)) {
                p[i] = append(p[i], j)
            }
        }
    }
    return p
}
''')),
]

SOLVE_PLAIN = src(r'''
package sudoku

// Solve fills the empty cells of b in place and reports whether a solution exists. It tries
// the digits 1-9 in the first empty cell and backtracks when a digit leads to a dead end.
func Solve(b *Board) bool {
    for i, v := range b {
        if v != 0 {
            continue
        }
        for d := 1; d <= 9; d++ {
            if fitsAt(b, i, d) {
                b[i] = d
                if Solve(b) {
                    return true
                }
                b[i] = 0
            }
        }
        return false
    }
    return true
}

// fitsAt reports whether digit d can go in cell i without repeating a peer.
func fitsAt(b *Board, i, d int) bool {
    for _, j := range peers[i] {
        if b[j] == d {
            return false
        }
    }
    return true
}
''')

SOLVE = [
    src(r'''
package sudoku

import "math/bits"

// allDigits is the mask with bits 1 to 9 set: every digit is still possible.
const allDigits = 0x3FE

// Solve fills the empty cells of b in place and reports whether a solution exists.
//
// For every row, column and box it keeps a 9-bit mask of the digits already used, so the
// candidates of a cell are the digits missing from its three masks. Each step fills the
// empty cell with the fewest candidates: a cell with one candidate is a forced move
// (constraint propagation), and a cell with more is a guess that is undone when it leads to
// a dead end (backtracking).
func Solve(b *Board) bool {
    var s solver
    for i, v := range b {
        if v == 0 {
            continue
        }
'''),
    ("givens", src(r'''
        if s.used(i)&(1<<v) != 0 {
            return false // two givens already conflict
        }
''')),
    src(r'''
        s.place(i, v)
    }
    return s.search(b)
}

type solver struct {
    rows, cols, boxes [9]uint16
}

func box(i int) int { return i/27*3 + i%9/3 }

func (s *solver) used(i int) uint16 {
    return s.rows[i/9] | s.cols[i%9] | s.boxes[box(i)]
}

func (s *solver) place(i, v int) {
    bit := uint16(1) << v
    s.rows[i/9] |= bit
    s.cols[i%9] |= bit
    s.boxes[box(i)] |= bit
}

func (s *solver) remove(i, v int) {
    bit := uint16(1) << v
    s.rows[i/9] &^= bit
    s.cols[i%9] &^= bit
    s.boxes[box(i)] &^= bit
}

// search fills the remaining empty cells and undoes its own moves when it fails.
func (s *solver) search(b *Board) bool {
    best, bestCount := -1, 10
    var bestCand uint16
    for i, v := range b {
        if v != 0 {
            continue
        }
        cand := allDigits &^ s.used(i)
        n := bits.OnesCount16(cand)
        if n == 0 {
            return false // dead end: no digit fits this cell
        }
        if n < bestCount {
            best, bestCount, bestCand = i, n, cand
            if n == 1 {
                break // a forced move, no need to look further
            }
        }
    }
    if best == -1 {
        return true // no empty cell left
    }
    for v := 1; v <= 9; v++ {
        if bestCand&(1<<v) == 0 {
            continue
        }
        b[best] = v
        s.place(best, v)
        if s.search(b) {
            return true
        }
        s.remove(best, v)
        b[best] = 0
    }
    return false
}
'''),
]

MAIN = [
    src(r'''
// Command sudoku solves the puzzles in a file: one puzzle per line, 81 cells each.
package main

import (
    "bufio"
    "fmt"
    "os"
    "strings"

    "gitforge.example/pema-lhamo/sudoku-go/sudoku"
)

func main() {
    if len(os.Args) != 2 {
        fmt.Fprintln(os.Stderr, "usage: sudoku PUZZLE_FILE")
        os.Exit(2)
    }
    file, err := os.Open(os.Args[1])
    if err != nil {
        fmt.Fprintln(os.Stderr, err)
        os.Exit(1)
    }
    defer file.Close()

    scanner := bufio.NewScanner(file)
    number, failed := 0, 0
    for scanner.Scan() {
        line := strings.TrimSpace(scanner.Text())
'''),
    ("!comments", "        if line == \"\" {\n            continue\n        }\n"),
    ("comments", "        if line == \"\" || strings.HasPrefix(line, \"#\") {\n            continue // blank lines and comments\n"
                 "        }\n"),
    src(r'''
        number++
        board, err := sudoku.Parse(line)
        if err != nil {
            fmt.Printf("puzzle %d: %v\n\n", number, err)
            failed++
            continue
        }
        if !sudoku.Solve(&board) {
            fmt.Printf("puzzle %d: no solution\n\n", number)
            failed++
            continue
        }
        fmt.Printf("puzzle %d: solved\n%s\n", number, board)
    }
    if err := scanner.Err(); err != nil {
        fmt.Fprintln(os.Stderr, err)
        os.Exit(1)
    }
    fmt.Printf("%d puzzles, %d solved\n", number, number-failed)
}
'''),
]

EASY = "53..7....6..195....98....6.8...6...34..8.3..17...2...6.6....28....419..5....8..79"
SECOND = "54.263...7.1...4....2.......9..2..6.31.4.8.92.5..7..1.......8....4...2.3...794.51"

PUZZLES = [
    ("comments", "# One puzzle per line: 81 cells, '.' for an empty cell.\n"),
    EASY + "\n" + SECOND + "\n",
    ("comments", "# the next one has two 5s in its first row\n"),
    "55..7....6..195....98....6.8...6...34..8.3..17...2...6.6....28....419..5....8..79\n",
]

BOARD_TEST = [
    src(r'''
package sudoku

import (
'''),
    ("validate", '    "errors"\n'),
    src(r'''
    "strings"
    "testing"
)

const easy = "53..7....6..195....98....6.8...6...34..8.3..17...2...6.6....28....419..5....8..79"

func TestParseReadsGivensAndBlanks(t *testing.T) {
    b, err := Parse(easy)
    if err != nil {
        t.Fatal(err)
    }
    if b[0] != 5 || b[1] != 3 || b[2] != 0 || b[80] != 9 {
        t.Errorf("unexpected cells: %v", b[:3])
    }
}

func TestParseIgnoresLayout(t *testing.T) {
    grid := "53. .7. ...\n6.. 195 ...\n.98 ... .6.\n8.. .6. ..3\n4.. 8.3 ..1\n7.. .2. ..6\n.6. ... 28.\n... 419 ..5\n... .8. .79\n"
    a, err := Parse(grid)
    if err != nil {
        t.Fatal(err)
    }
    b, _ := Parse(easy)
    if a != b {
        t.Error("the same puzzle with spaces and line breaks should give the same board")
    }
}
'''),
    ("!tables", src(r'''

func TestParseRejectsShortInput(t *testing.T) {
    if _, err := Parse(easy[:80]); err == nil {
        t.Error("80 cells should be refused")
    }
}
''')),
    ("tables", src(r'''

func TestParseRejectsBadInput(t *testing.T) {
    cases := []struct {
        name, text string
    }{
        {"too short", easy[:80]},
        {"too long", easy + "1"},
        {"a letter", "x" + easy[1:]},
        {"empty", ""},
    }
    for _, c := range cases {
        if _, err := Parse(c.text); err == nil {
            t.Errorf("%s: expected an error", c.name)
        }
    }
}
''')),
    ("validate", src(r'''

func TestParseFindsConflicts(t *testing.T) {
    if _, err := Parse("55" + easy[2:]); !errors.Is(err, ErrConflict) {
        t.Errorf("expected ErrConflict, got %v", err)
    }
}
''')),
    src(r'''

func TestStringShowsBoxes(t *testing.T) {
    b, _ := Parse(easy)
    if first := strings.SplitN(b.String(), "\n", 2)[0]; first != "53. .7. ..." {
        t.Errorf("first line is %q", first)
    }
}
'''),
]

SOLVE_TEST = [
    src(r'''
package sudoku

'''),
    ("!tables", 'import "testing"\n'),
    ("tables", 'import (\n    "strings"\n    "testing"\n)\n'),
    src(r'''

const easySolution = "534678912672195348198342567859761423426853791713924856961537284287419635345286179"

func TestSolveEasy(t *testing.T) {
    b, err := Parse(easy)
    if err != nil {
        t.Fatal(err)
    }
    if !Solve(&b) {
        t.Fatal("expected a solution")
    }
    if want, _ := Parse(easySolution); b != want {
        t.Errorf("wrong solution:\n%s", b)
    }
}

func TestSolutionKeepsTheRules(t *testing.T) {
    b, _ := Parse(easy)
    Solve(&b)
    if err := b.Validate(); err != nil {
        t.Error(err)
    }
    for i, v := range b {
        if v == 0 {
            t.Fatalf("cell %d is still empty", i)
        }
    }
}
'''),
    ("mrv", src(r'''

func TestSolveEmptyBoard(t *testing.T) {
    var b Board
    if !Solve(&b) || b.Validate() != nil {
        t.Error("an empty board has solutions and the solver should find one")
    }
}
''')),
    ("givens", src(r'''

func TestSolveRejectsConflictingGivens(t *testing.T) {
    var b Board
    b[0], b[1] = 7, 7
    if Solve(&b) {
        t.Error("two 7s in the first row cannot be solved")
    }
}
''')),
    ("tables", src(r'''

func TestSolveReportsNoSolution(t *testing.T) {
    // valid givens, but no digit fits the first cell: 1-8 are in its row and 9 in its column
    b, err := Parse(".12345678" + "9........" + strings.Repeat(".", 63))
    if err != nil {
        t.Fatal(err)
    }
    if Solve(&b) {
        t.Error("expected no solution")
    }
}
''')),
]

README_V1 = src("""
# sudoku-go

A sudoku solver in Go. Work in progress: puzzles can be parsed and printed.
""")

README = src("""
# sudoku-go

A sudoku solver in Go, with no dependencies outside the standard library.

## Use

    make build
    ./bin/sudoku puzzles/easy.txt

A puzzle file has one puzzle per line: 81 cells, row by row, with digits for the
givens and `.` or `0` for empty cells. Blank lines and lines starting with `#`
are skipped. Puzzles whose givens repeat a digit are reported, not solved.

## How it solves

For every row, column and box the solver keeps a 9-bit mask of the digits that
are already used. The candidates of a cell are the digits missing from its three
masks. Each step fills the empty cell with the fewest candidates: a cell with one
candidate is a forced move, and a cell with more is a guess that is undone when
it leads to a dead end. The first version tried the cells in order and was much
slower on puzzles with few givens.

## Tests

    make test
""")

DATES = [
    ("2026-03-07 15:20", "Parse puzzles from a line of 81 cells"),
    ("2026-03-09 21:10", "Check the givens for conflicts with a table of peers"),
    ("2026-03-14 18:40", "Solve with plain backtracking"),
    ("2026-03-18 22:05", "Fill the cell with the fewest candidates first\n\nBacktracking over the cells in order "
                         "explored a huge number of\npositions on puzzles with few givens. Bit masks per row, column "
                         "and\nbox make the candidates of a cell cheap, so the solver can always\nfill the most "
                         "constrained cell; a cell with one candidate is a forced\nmove."),
    ("2026-03-21 16:30", "Add the command-line tool and a puzzle file"),
    ("2026-03-28 20:45", "Make Solve refuse boards whose givens already conflict"),
    ("2026-04-04 19:15", "Skip comment lines and blank lines in puzzle files"),
    ("2026-04-11 17:50", "Table-driven tests for bad input and unsolvable puzzles"),
    ("2026-04-18 21:30", "README: puzzle format and how the solver works"),
]


def files(enabled):
    on = set(enabled)
    out = {
        "go.mod": GO_MOD,
        ".gitignore": GITIGNORE,
        "README.md": README if "readme" in on else README_V1,
        "sudoku/board.go": tabify(assemble(BOARD, enabled)),
        "sudoku/board_test.go": tabify(assemble(BOARD_TEST, enabled)),
    }
    if "solve" in on:
        out["sudoku/solve.go"] = tabify(assemble(SOLVE, enabled)) if "mrv" in on else tabify(SOLVE_PLAIN)
        out["sudoku/solve_test.go"] = tabify(assemble(SOLVE_TEST, enabled))
    if "cli" in on:
        out["main.go"] = tabify(assemble(MAIN, enabled))
        out["Makefile"] = MAKEFILE
        out["puzzles/easy.txt"] = assemble(PUZZLES, enabled)
    return out


COMMITS = [Commit(ME, date, message, write=files(FEATURES[:index + 1]))
           for index, (date, message) in enumerate(DATES)]

PROGRAM_OUTPUT = src("""
puzzle 1: solved
534 678 912
672 195 348
198 342 567

859 761 423
426 853 791
713 924 856

961 537 284
287 419 635
345 286 179

puzzle 2: solved
549 263 187
731 589 426
682 147 935

497 321 568
316 458 792
258 976 314

175 632 849
964 815 273
823 794 651

puzzle 3: two cells in the same row, column or box hold the same digit

3 puzzles, 2 solved
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    tests = go_tests(tree, "sudoku")
    run_output = go_test_v([(MODULE, None, ""), (MODULE + "/sudoku", tests, "0.004s")]) + PROGRAM_OUTPUT
    build = Build(
        environment="Docker image golang:1.22.10-bookworm",
        build_command="make build",
        build_log="go vet ./...\ngo build -o bin/sudoku .\n",
        run_command="go test -v ./... && ./bin/sudoku puzzles/easy.txt",
        run_exit_code=0,
        run_output=run_output,
    )
    expected = {
        "summary": "Two resume projects: a genuine Go repository with passing tests, and a second project with no "
                   "link and no repository whose claims cannot be checked.",
        "persona": "Explains the bit masks, why the cell with the fewest candidates is filled first, the change "
                   "from plain backtracking and the conflicting-givens fix; about the survey project gives a "
                   "plausible account that cannot be checked against anything.",
        "authorship": "Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Backend Engineering Intern (Go)", "must": 4, "nice": 2},
        "projects": [
            {"name": "Sudoku Solver", "repo": REPO, "url": URL, "dates_text": "Mar 2026 - Apr 2026", "bullets": 3,
             "verdict": "Author"},
            {"name": "Canteen Queue Survey", "repo": None, "url": None, "dates_text": "Oct 2025", "bullets": 2,
             "verdict": "Inconclusive"},
        ],
        "repos": {
            REPO: {
                "language": "go",
                "build": "success",
                "run_exit_code": 0,
                "tests_total": len(tests),
                "tests_failed": 0,
                "tests_reported_as": "go test -v: one '--- PASS' line per test and 'ok' per package",
                "bulk_import": False,
                "team": False,
                "suspicious": False,
                "timeline": "consistent",
                "candidate_author": ME.name,
                "candidate_email": ME.email,
                "candidate_handle": "pema-lhamo",
                "negatives": [],
                "refactor_commit": "Fill the cell with the fewest candidates first",
                "removed_identifiers": ["fitsAt"],
                "fix_commit": "Make Solve refuse boards whose givens already conflict",
                "constants": {"allDigits": "0x3FE"},
                "manifests": ["go.mod", "Makefile"],
                "third_party_dependencies": [],
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "Sudoku Solver", "repo": REPO,
             "bullet_contains": "combines constraint propagation with backtracking",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "sudoku/solve.go search() fills the cell with the fewest candidates and undoes failed guesses."},
            {"project": "Sudoku Solver", "repo": REPO, "bullet_contains": "as 9-bit masks",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "sudoku/solve.go solver keeps rows, cols and boxes as [9]uint16 masks."},
            {"project": "Sudoku Solver", "repo": REPO, "bullet_contains": "Wrote table-driven tests",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "TestParseRejectsBadInput loops over a table of cases; go test -v reports every test PASS."},
            {"project": "Canteen Queue Survey", "repo": None, "bullet_contains": "Analysed 240 survey responses",
             "status": "unverifiable", "accept": ["unverifiable"],
             "why": "No link and no repository for this project."},
            {"project": "Canteen Queue Survey", "repo": None, "bullet_contains": "proposed a token system",
             "status": "unverifiable", "accept": ["unverifiable"],
             "why": "No link and no repository for this project."},
        ],
        "notes": "The missing repository is not a negative signal: questions about the second project can only "
                 "be judged from the answers, and its verdict stays Inconclusive. The overall verdict rests on the "
                 "Go project.",
    }
    return CandidateSpec(id="syn_07", resume=RESUME, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
