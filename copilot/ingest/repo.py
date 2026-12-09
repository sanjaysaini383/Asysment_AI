"""Repository facts read from branch `main`: files, README, to-dos, dependencies, entry points,
symbols, constants, tests, history, suspicious text and vocabulary.

Every read goes through git (never the working tree) and every list is sorted, so the same
repository always gives the same facts. Parsing is scanner and regex based: comments and string
literals are masked first (all offsets kept), then definitions are found per language and their
bodies are delimited by indentation (Python) or by brace matching (C-like languages). Python,
JavaScript/TypeScript, Java, C and C++ are covered well; C#, Go, Kotlin, Rust, PHP, Swift and
shell on a best-effort basis; any other file still gets its line count, kind and history.

Public API: `analyze_repo`, `read_text`, `read_lines`, `commit_diff`, `find_sites`,
`symbols_named` (contracts in doc/ARCHITECTURE.md).
"""
from __future__ import annotations

import array
import bisect
import heapq
import itertools
import json
import operator
import posixpath
import re
from collections import OrderedDict
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .. import config, gitrepo, sanitize, textutil
from ..model import CommitDiff, Constant, Dependency, FileInfo, RepoFacts, Symbol, TextSpan

__all__ = ["analyze_repo", "read_text", "read_lines", "commit_diff", "find_sites", "symbols_named"]

# Work bounds (files and bytes) on top of copilot/config.py.
_LARGE_BATCH_BYTES = 32 * 1024 * 1024      # large files are read in batches of about this size
_LARGE_TOTAL_BYTES = 256 * 1024 * 1024     # large files beyond this budget are not listed
_CACHE_BUDGET_BYTES = 64 * 1024 * 1024     # file texts kept in RepoFacts.cache by analyze_repo
_SITE_MAX_LINES = 300_000                  # lines indexed for find_sites
_ENTRY_SPAN_LINES = 30                     # span of an entry point whose main block is unknown

# (path, error) of files whose parsing failed during the last analyze_repo call (diagnostics only).
_LAST_ERRORS: List[Tuple[str, str]] = []

# ============================================================================================= tables

CODE_LANGUAGES = frozenset(
    "python javascript typescript java kotlin c cpp csharp go rust ruby php swift shell".split())
_SOURCE_MARKUP = frozenset(("html", "css", "sql"))          # source files, not programming languages
_COUNTED_LANGUAGES = CODE_LANGUAGES | _SOURCE_MARKUP
_KIND_RANK = {"code": 0, "test": 1, "doc": 2, "config": 3, "data": 4, "other": 5}

_EXT_LANG = {
    ".py": "python", ".pyw": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".c": "c", ".h": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".c++": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".hxx": "cpp", ".h++": "cpp", ".ipp": "cpp", ".tpp": "cpp", ".inl": "cpp", ".cu": "cpp",
    ".cuh": "cpp",
    ".cs": "csharp", ".go": "go", ".rs": "rust",
    ".rb": "ruby", ".rake": "ruby", ".gemspec": "ruby",
    ".php": "php", ".swift": "swift",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".ksh": "shell", ".bats": "shell",
    ".sql": "sql",
    ".html": "html", ".htm": "html", ".xhtml": "html",
    ".css": "css", ".scss": "css", ".sass": "css", ".less": "css",
    ".md": "markdown", ".markdown": "markdown", ".mdx": "markdown",
    ".json": "json", ".jsonc": "json", ".json5": "json",
    ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
    ".xml": "xml", ".xsd": "xml", ".xsl": "xml", ".xslt": "xml", ".plist": "xml", ".svg": "xml",
    ".csproj": "xml", ".fsproj": "xml", ".vbproj": "xml",
    ".mk": "makefile", ".mak": "makefile", ".dockerfile": "dockerfile",
}
_NAME_LANG = {
    "makefile": "makefile", "gnumakefile": "makefile", "dockerfile": "dockerfile",
    "containerfile": "dockerfile", "gemfile": "ruby", "rakefile": "ruby", "vagrantfile": "ruby",
    "podfile": "ruby", "brewfile": "ruby",
}
_SHEBANG = (("python", "python"), ("node", "javascript"), ("deno", "typescript"), ("bash", "shell"),
            ("zsh", "shell"), ("ksh", "shell"), ("env sh", "shell"), ("/sh", "shell"),
            ("ruby", "ruby"), ("php", "php"))
_CPP_EXTS = frozenset(".cc .cpp .cxx .c++ .hpp .hh .hxx .h++ .ipp .tpp .inl .cu .cuh".split())

_BINARY_EXTS = frozenset("""
.png .jpg .jpeg .gif .bmp .ico .icns .webp .tif .tiff .psd .ai .eps .heic .avif .pdf .zip .gz .tgz .bz2
.xz .7z .rar .zst .lz4 .jar .war .ear .class .o .obj .a .lib .so .dll .dylib .exe .bin .wasm .pyc .pyo
.pyd .whl .egg .mp3 .mp4 .m4a .wav .ogg .oga .flac .aac .avi .mov .mkv .webm .wmv .flv .ttf .otf .woff
.woff2 .eot .sqlite .sqlite3 .db .parquet .feather .arrow .avro .orc .npy .npz .pkl .pickle .h5 .hdf5
.onnx .pt .pth .ckpt .safetensors .tflite .xlsx .xls .docx .doc .pptx .ppt .odt .ods .odp .key .numbers
.pages .iso .dmg .deb .rpm .apk .aab .ipa .swf .blend .fbx .glb .3ds .dat .keystore .jks .p12 .nupkg .gem
.snk .pfx .rlib .crate
""".split())

_VENDOR_DIRS_ANY = frozenset("""node_modules bower_components jspm_packages vendor vendors third_party
thirdparty third-party 3rdparty site-packages .venv venv __pycache__ .tox .eggs .git""".split())
_VENDOR_DIRS_TOP = frozenset("dist build out target obj .build pods carthage".split())
_VENDOR_SUFFIXES = (".min.js", ".min.mjs", ".min.css", "-min.js", ".bundle.js", ".js.map", ".css.map")

_TEST_DIRS = frozenset("test tests __tests__ __test__ spec specs e2e unittest unittests integrationtests".split())
_TEST_DIR_SUFFIXES = (".tests", ".test", "_tests", "_test", "-tests", "-test")   # C# "App.Tests", "unit_tests"
_DATA_DIRS = frozenset("""data datasets dataset fixtures fixture samples sample testdata test_data
test-data seed seeds examples example""".split())
_DOC_DIRS = frozenset("doc docs documentation wiki".split())
_DOC_EXTS = frozenset(".md .markdown .mdx .rst .txt .adoc .asciidoc .org .textile .tex".split())
_DOC_STEMS = frozenset("""readme changelog changes history authors contributors contributing news todo
notes install usage code_of_conduct security""".split())
_LICENSE_STEMS = frozenset("license licence copying notice unlicense".split())
_DATA_EXTS = frozenset(""".csv .tsv .jsonl .ndjson .parquet .feather .arrow .avro .orc .db .sqlite .sqlite3
.npy .npz .pkl .pickle .h5 .hdf5 .mat .xlsx .xls .ods .log .dat .geojson .gpx .kml""".split())
_CONFIG_EXTS = frozenset(".json .jsonc .json5 .yaml .yml .toml .xml .ini .cfg .conf .properties .plist .cmake "
                         ".lock .env .gradle .sln .csproj .fsproj .vbproj .mk .mak".split())
_ASSET_EXTS = frozenset((".svg",))
_MANIFEST_NAMES = frozenset("""package.json pyproject.toml setup.py setup.cfg pipfile environment.yml pom.xml
build.gradle build.gradle.kts settings.gradle settings.gradle.kts go.mod cargo.toml cmakelists.txt makefile
gnumakefile dockerfile gemfile composer.json package.swift meson.build deno.json build.sbt mix.exs
pubspec.yaml environment.yaml libs.versions.toml""".split())
_MANIFEST_SUFFIXES = (".csproj", ".fsproj", ".vbproj", ".gemspec", ".podspec")
_CONFIG_NAMES = frozenset("""package-lock.json yarn.lock pnpm-lock.yaml npm-shrinkwrap.json poetry.lock
pipfile.lock cargo.lock gemfile.lock composer.lock go.sum tsconfig.json jsconfig.json .gitignore
.gitattributes .gitmodules .dockerignore .editorconfig .npmrc .nvmrc .npmignore .babelrc .eslintignore
.prettierignore .browserslistrc .flake8 .pylintrc .coveragerc .pre-commit-config.yaml tox.ini pytest.ini
mypy.ini manifest.in procfile .travis.yml jenkinsfile vagrantfile codecov.yml .gitlab-ci.yml netlify.toml
vercel.json renovate.json .clang-format .clang-tidy gradle.properties gradlew gradlew.bat mvnw mvnw.cmd
containerfile""".split())
_CONFIG_PREFIXES = (".eslintrc", ".prettierrc", ".stylelintrc", "docker-compose", "compose.", "dockerfile",
                    ".env", "tsconfig.", "jest.config.", "babel.config.", "webpack.config.", "vite.config.",
                    "rollup.config.", "vitest.config.", "karma.conf", ".babelrc", "makefile")
_CONFIG_DIRS = frozenset(".github .circleci .gitlab .devcontainer .vscode .idea".split())
_REQUIREMENTS = re.compile(r"^(?:[\w.-]*requirements[\w.-]*|constraints[\w.-]*)\.(?:txt|in)$")
_TEST_NAME = re.compile(
    r"^(?:test_.+\.(?:py|c|cc|cpp|cxx|rb|sh|rs|php|go)"
    r"|.+_tests?\.(?:py|go|c|cc|cpp|cxx|rb|sh|js|ts|rs|php|kt|swift|cs|java)"
    r"|.+\.(?:test|spec)\.[cm]?[jt]sx?"
    r"|.+(?:Test|Tests|TestCase|IT|Spec|Specs)\.(?:java|kt|cs|php|swift|scala|groovy|vb)"
    r"|Test[A-Z]\w*\.(?:java|kt|cs|php)"
    r"|.+_spec\.rb|.+_unittest\.(?:cc|cpp)|conftest\.py|tests?\.(?:py|rs|c|cc|cpp|rb|go)|.+\.bats)$")
_ENTRY_STEMS = frozenset("server app main index cli".split())
# File names that mark the program start at any depth (a C# Program.cs in src/App/, Sources/App/main.swift,
# cmd/tool/main.go), per language.
_DEEP_ENTRY_STEMS = {"program": ("csharp",), "main": ("go", "swift", "rust", "csharp", "c", "cpp", "kotlin", "java",
                                                       "python"), "__main__": ("python",)}
_BIN_DIRS = frozenset("bin exe cmd scripts".split())   # bin/<tool> (Ruby, PHP, shell), cmd/<tool>/main.go

_PY_STDLIB = frozenset("""
__future__ __main__ _thread _io _ast _collections_abc _weakref abc aifc argparse array ast asynchat
asyncio asyncore atexit audioop base64 bdb binascii binhex bisect builtins bz2 calendar cgi cgitb chunk
cmath cmd code codecs codeop collections colorsys compileall concurrent configparser contextlib
contextvars copy copyreg cProfile crypt csv ctypes curses dataclasses datetime dbm decimal difflib dis
distutils doctest email encodings ensurepip enum errno faulthandler fcntl filecmp fileinput fnmatch
formatter fractions ftplib functools gc getopt getpass gettext glob graphlib grp gzip hashlib heapq hmac
html http idlelib imaplib imghdr imp importlib inspect io ipaddress itertools json keyword lib2to3
linecache locale logging lzma mailbox mailcap marshal math mimetypes mmap modulefinder msilib msvcrt
multiprocessing netrc nis nntplib ntpath nturl2path numbers opcode operator optparse os ossaudiodev
parser pathlib pdb pickle pickletools pipes pkgutil platform plistlib poplib posix posixpath pprint
profile pstats pty pwd py_compile pyclbr pydoc pydoc_data pyexpat queue quopri random re readline
reprlib resource rlcompleter runpy sched secrets select selectors shelve shlex shutil signal site smtpd
smtplib sndhdr socket socketserver spwd sqlite3 sre_compile sre_constants sre_parse ssl stat statistics
string stringprep struct subprocess sunau symbol symtable sys sysconfig syslog tabnanny tarfile
telnetlib tempfile termios textwrap this threading time timeit tkinter token tokenize tomllib trace
traceback tracemalloc tty turtle turtledemo types typing unicodedata unittest urllib uu uuid venv
warnings wave weakref webbrowser winreg winsound wsgiref xdrlib xml xmlrpc zipapp zipfile zipimport
zlib zoneinfo
""".split())

_NODE_BUILTINS = frozenset("""
assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns
domain events fs http http2 https inspector module net os path perf_hooks process punycode querystring
readline repl stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads
zlib
""".split())

_C_HEADERS = frozenset("""
assert.h complex.h ctype.h errno.h fenv.h float.h inttypes.h iso646.h limits.h locale.h math.h setjmp.h
signal.h stdalign.h stdarg.h stdatomic.h stdbit.h stdbool.h stdckdint.h stddef.h stdint.h stdio.h
stdlib.h stdnoreturn.h string.h tgmath.h threads.h time.h uchar.h wchar.h wctype.h
""".split())
_CPP_HEADERS = frozenset("""
algorithm any array atomic barrier bit bitset cassert ccomplex cctype cerrno cfenv cfloat charconv chrono
cinttypes ciso646 climits clocale cmath codecvt compare complex concepts condition_variable coroutine
csetjmp csignal cstdalign cstdarg cstdbool cstddef cstdint cstdio cstdlib cstring ctgmath ctime cuchar
cwchar cwctype deque exception execution expected filesystem flat_map flat_set format forward_list
fstream functional future generator initializer_list iomanip ios iosfwd iostream istream iterator latch
limits list locale map mdspan memory memory_resource mutex new numbers numeric optional ostream print
queue random ranges ratio regex scoped_allocator semaphore set shared_mutex source_location span
spanstream sstream stack stacktrace stdexcept stdfloat stop_token streambuf string string_view strstream
syncstream system_error text_encoding thread tuple type_traits typeindex typeinfo unordered_map
unordered_set utility valarray variant vector version
""".split())
_SYSTEM_HEADERS = frozenset("""
aio.h alloca.h cpio.h dirent.h dlfcn.h endian.h err.h error.h execinfo.h fcntl.h features.h fmtmsg.h
fnmatch.h ftw.h getopt.h glob.h grp.h iconv.h ifaddrs.h langinfo.h libgen.h libintl.h malloc.h
monetary.h mqueue.h ndbm.h netdb.h nl_types.h poll.h pthread.h pwd.h regex.h sched.h search.h
semaphore.h spawn.h strings.h stropts.h syslog.h tar.h termios.h trace.h ulimit.h unistd.h utime.h
utmp.h utmpx.h wordexp.h windows.h winsock2.h ws2tcpip.h io.h process.h direct.h conio.h intrin.h
immintrin.h emmintrin.h xmmintrin.h x86intrin.h arm_neon.h
""".split())
_SYSTEM_HEADER_DIRS = ("sys/", "linux/", "asm/", "bits/", "netinet/", "arpa/", "net/", "mach/")
_JAVA_STD_PREFIXES = ("java.", "javax.", "jdk.", "sun.", "com.sun.", "org.w3c.", "org.xml.sax",
                      "org.ietf.", "org.omg.", "kotlin.")
_CS_STD_PREFIXES = ("System", "Microsoft.CSharp", "Microsoft.VisualBasic", "Microsoft.Win32", "Windows")
_RUST_STD = frozenset("std core alloc proc_macro test".split())
_RUST_SKIP = frozenset("crate self super".split())
_RUBY_STDLIB = frozenset("""
abbrev base64 benchmark bigdecimal bundler cgi coverage csv date dbm debug delegate did_you_mean digest drb
english erb etc expect fcntl fiddle fileutils find forwardable gdbm getoptlong io ipaddr irb json logger
matrix minitest monitor mutex_m net nkf objspace observer open-uri open3 openssl optparse ostruct pathname
pp prettyprint prime pstore psych pty racc rake rdoc readline reline resolv rexml rinda ripper rss
rubygems securerandom set shellwords singleton socket stringio strscan syslog tempfile test time timeout
tmpdir tracer tsort un unicode_normalize uri weakref webrick yaml zlib English
""".split())
_SWIFT_STD = frozenset("""
Swift Foundation Dispatch Darwin Glibc Musl WinSDK Combine SwiftUI UIKit AppKit Cocoa XCTest Testing os OSLog
CoreData CoreGraphics CoreFoundation CoreLocation CoreImage CoreText CoreMedia CoreBluetooth CoreML Metal
MetalKit QuartzCore AVFoundation AVKit WebKit MapKit Network Security CryptoKit CloudKit StoreKit HealthKit
HomeKit GameKit GameplayKit SpriteKit SceneKit RealityKit ARKit Vision Speech Contacts EventKit Photos
PhotosUI UserNotifications Intents WidgetKit Observation RegexBuilder ObjectiveC Accelerate Compression
Charts SwiftData TabularData Synchronization Distributed _Concurrency FoundationNetworking FoundationXML
""".split())

# =================================================================================== small helpers

_WS = re.compile(r"\s*")
_WORD = re.compile(r"[A-Za-z_$][\w$]*")
_NUMERIC_TERM = re.compile(r"^[\d.]+$")
_IDENT3 = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_BRACES = re.compile(r"[{}]")
_PAREN_RE = {("(", ")"): re.compile(r"[()]"), ("[", "]"): re.compile(r"[\[\]]"),
             ("{", "}"): re.compile(r"[{}]")}


def _blank(text: str) -> str:
    """Same length, newlines kept, every other character a space."""
    if "\n" not in text:
        return " " * len(text)
    return "\n".join(" " * len(line) for line in text.split("\n"))


def _nocr(line: str) -> str:
    return line[:-1] if line.endswith("\r") else line


def _ext(base_lower: str) -> str:
    dot = base_lower.rfind(".")
    return base_lower[dot:] if dot > 0 else ""


def _harness_lines(text: str) -> List[str]:
    """Lines exactly as the harness counts them: split on \\n, one trailing empty element dropped."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _line_starts(text: str) -> "array.array[int]":
    """Offset of the first character of every line (one entry per element of text.split("\\n")),
    as a compact array (bisect works on it like on a list)."""
    lengths = [len(line) for line in text.split("\n")]
    starts = array.array("q", [0])
    # start of line k = sum of the lengths of the lines before it + one newline each
    starts.extend(map(operator.add, itertools.accumulate(lengths[:-1]), itertools.count(1)))
    return starts


def _skip_ws(code: str, i: int) -> int:
    return _WS.match(code, i).end()


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$"


def _match(code: str, pos: int, open_ch: str = "(", close_ch: str = ")", limit: int = 4000) -> int:
    """Index of the bracket closing the one at `pos` within `limit` characters, or -1. The default
    limit fits any real parameter list; pass a larger one for spans that may be long (call bodies)."""
    if pos < 0 or pos >= len(code) or code[pos] != open_ch:
        return -1
    depth = 0
    for m in _PAREN_RE[(open_ch, close_ch)].finditer(code, pos, min(len(code), pos + limit)):
        if m.group() == open_ch:
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return m.start()
    return -1


def _match_angle(text: str, pos: int, limit: int = 400) -> int:
    depth = 0
    for k in range(pos, min(len(text), pos + limit)):
        ch = text[k]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth == 0:
                return k
        elif ch in ";{}":
            return -1
    return -1


def _strip_angles(text: str) -> str:
    """Remove balanced <...> groups (template and generic arguments)."""
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"<[^<>]*>", " ", text)
    return text


def _brace_pairs(code: str) -> Dict[int, int]:
    """{open brace index: matching close index}; unmatched opens close at the end of the text."""
    pairs: Dict[int, int] = {}
    stack: List[int] = []
    for m in _BRACES.finditer(code):
        if m.group() == "{":
            stack.append(m.start())
        elif stack:
            pairs[stack.pop()] = m.start()
    last = max(0, len(code) - 1)
    for pos in stack:
        pairs[pos] = last
    return pairs


def _find_body_brace(code: str, start: int, limit: int = 800, line_bound: bool = False) -> int:
    """First '{' at bracket depth 0 after `start`, or -1 when a ';' or '}' comes first. With
    `line_bound` (languages where a body is optional) a line break also ends the search unless the
    next line starts with '{' or ':'."""
    depth = 0
    n = len(code)
    for k in range(start, min(n, start + limit)):
        ch = code[k]
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth = max(0, depth - 1)
        elif ch == "{" and depth == 0:
            return k
        elif ch in ";}" and depth == 0:
            return -1
        elif ch == "\n" and depth == 0 and line_bound:
            nxt = _skip_ws(code, k + 1)
            prev = _prev_index(code, k)
            if (nxt >= n or code[nxt] not in "{:") and (prev < 0 or code[prev] not in ":,"):
                return -1
    return -1


def _expr_end(code: str, start: int, limit: int = 5000) -> int:
    """Index of the last character of an expression that starts at `start` (arrow bodies, `= expr`)."""
    n = len(code)
    start = _skip_ws(code, start)
    depth = 0
    last = start
    k = start
    stop = min(n, start + limit)
    while k < stop:
        ch = code[k]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and ch in ";,":
            break
        elif depth == 0 and ch == "\n":
            prev = code[last] if last < n else ""
            nxt_i = _skip_ws(code, k + 1)
            nxt = code[nxt_i] if nxt_i < n else ""
            if prev not in "=([{,+-*/%&|?:<>!" and nxt not in ".?:+-*/%&|)]}":
                break
        if not ch.isspace():
            last = k
        k += 1
    return min(max(last, start), max(0, n - 1))


def _boundary(code: str, pos: int, limit: int = 800) -> int:
    """Index just after the statement boundary (';', '{', '}' or a single ':') before `pos`."""
    i = pos - 1
    stop = max(0, pos - limit)
    while i >= stop:
        ch = code[i]
        if ch in ";{}":
            return i + 1
        if ch == ":" and (i == 0 or code[i - 1] != ":") and code[i + 1:i + 2] != ":":
            return i + 1
        i -= 1
    return stop


def _sweep(code: str, cands: List[tuple], visit: Callable[[tuple, List[int]], None]) -> None:
    """Call visit(candidate, stack of enclosing open braces) for candidates sorted by position."""
    braces = [(m.start(), m.group()) for m in _BRACES.finditer(code)]
    stack: List[int] = []
    bi = 0
    for cand in cands:
        pos = cand[0]
        while bi < len(braces) and braces[bi][0] < pos:
            at, ch = braces[bi]
            if ch == "{":
                stack.append(at)
            elif stack:
                stack.pop()
            bi += 1
        visit(cand, stack)


def _test_name(description: str) -> str:
    """A test case description as an identifier-like name."""
    name = re.sub(r"[^A-Za-z0-9]+", "_", description).strip("_").lower()
    if len(name) > 60:
        cut = name[:60]
        name = cut[:cut.rfind("_")] if cut.rfind("_") > 20 else cut
    if name[:1].isdigit():
        name = "test_" + name
    return name


def _in_blocks(line: int, blocks: Sequence[Tuple[int, int]]) -> bool:
    return any(a <= line <= b for a, b in blocks)


def _overlaps(start: int, end: int, blocks: Sequence[Tuple[int, int]]) -> bool:
    return any(not (end < a or start > b) for a, b in blocks)


# ============================================================================== file classification


def _vendored(path: str) -> bool:
    parts = path.split("/")
    dirs = [d.lower() for d in parts[:-1]]
    if dirs and dirs[0] in _VENDOR_DIRS_TOP:
        return True
    if any(d in _VENDOR_DIRS_ANY for d in dirs):
        return True
    return parts[-1].lower().endswith(_VENDOR_SUFFIXES)


def _language(path: str, data: Optional[bytes], has_cpp: bool) -> str:
    base = path.rsplit("/", 1)[-1]
    lower = base.lower()
    if lower in _NAME_LANG:
        return _NAME_LANG[lower]
    if lower.startswith(("dockerfile.", "containerfile.")):
        return "dockerfile"
    if lower.startswith("makefile."):
        return "makefile"
    ext = _ext(lower)
    if ext == ".h":
        return "cpp" if has_cpp else "c"
    if ext in _EXT_LANG:
        return _EXT_LANG[ext]
    if not ext and data is not None and data.startswith(b"#!"):
        first = data[:160].split(b"\n", 1)[0].decode("ascii", "replace").lower()
        for key, lang in _SHEBANG:
            if key in first:
                return lang
    return "other"


def _is_binary(path: str, data: bytes) -> bool:
    return _ext(path.rsplit("/", 1)[-1].lower()) in _BINARY_EXTS or b"\0" in data[:8000]


def _is_manifest(path: str) -> bool:
    if _vendored(path):
        return False
    parts = path.split("/")
    lower = parts[-1].lower()
    if lower in _MANIFEST_NAMES or lower.endswith(_MANIFEST_SUFFIXES) or _REQUIREMENTS.match(lower):
        return True
    return len(parts) > 1 and parts[-2].lower() == "requirements" and lower.endswith(".txt")


def _is_config_name(lower: str, dirs: List[str]) -> bool:
    if lower in _CONFIG_NAMES or lower in _MANIFEST_NAMES or lower.endswith(_MANIFEST_SUFFIXES) \
            or _REQUIREMENTS.match(lower):
        return True
    if dirs and dirs[-1] == "requirements" and lower.endswith(".txt"):
        return True
    if lower.startswith(_CONFIG_PREFIXES):
        return True
    return bool(dirs) and dirs[0] in _CONFIG_DIRS


def _looks_minified(data: Optional[bytes]) -> bool:
    """Generated (minified or bundled) JS/CSS: very long lines on average."""
    if not data or len(data) < 2000:
        return False
    return len(data) / (data.count(b"\n") + 1) > 250


def _mostly_symbols(data: Optional[bytes]) -> bool:
    """True for text that is mostly numbers and punctuation (traces, expected outputs), not prose."""
    if not data:
        return False
    sample = data[:4000].decode("utf-8", "replace")
    visible = [c for c in sample if not c.isspace()]
    if len(visible) < 8:
        return False
    return sum(1 for c in visible if c.isalpha()) < 0.3 * len(visible)


def _classify(path: str, binary: bool, language: str, data: Optional[bytes] = None) -> str:
    """FileInfo.kind: code, test, doc, config, data or other."""
    parts = path.split("/")
    base = parts[-1]
    lower = base.lower()
    dirs = [d.lower() for d in parts[:-1]]
    ext = _ext(lower)
    stem = lower[:len(lower) - len(ext)] if ext else lower
    if _vendored(path) or (language in ("javascript", "typescript", "css") and _looks_minified(data)):
        return "other"
    in_test = any(d in _TEST_DIRS or d.endswith(_TEST_DIR_SUFFIXES) for d in dirs)
    in_data = any(d in _DATA_DIRS for d in dirs)
    if binary:
        return "data" if (ext in _DATA_EXTS or in_data) else "other"
    if stem in _LICENSE_STEMS:
        return "other"
    code_lang = language in CODE_LANGUAGES
    if code_lang and (in_test or _TEST_NAME.match(base)):
        return "test"
    if _is_config_name(lower, dirs):
        return "config"
    if language == "markdown" or ext in _DOC_EXTS or (not ext and stem in _DOC_STEMS):
        if ext == ".txt" and (in_test or in_data or _mostly_symbols(data)):
            return "data"
        return "doc"
    if ext in _DATA_EXTS:
        return "data"
    if (in_data or in_test) and not code_lang:
        return "data"
    if ext in _ASSET_EXTS:
        return "other"
    if any(d in _DOC_DIRS for d in dirs) and not code_lang and language not in _SOURCE_MARKUP:
        return "doc"
    if ext in _CONFIG_EXTS or language in ("json", "yaml", "toml", "xml", "makefile", "dockerfile"):
        return "config"
    if code_lang or language in _SOURCE_MARKUP:
        return "code"
    return "other"


def _cap_key(path: str) -> tuple:
    """Priority of a file when the repository has more files than MAX_FILES_ANALYZED."""
    lower = path.rsplit("/", 1)[-1].lower()
    binary = _ext(lower) in _BINARY_EXTS
    kind = _classify(path, binary, _language(path, None, False))
    return (_vendored(path), _KIND_RANK.get(kind, 5), path.count("/"), path)


# ===================================================================================== source file


class _Src(object):
    """One text file being parsed: its text plus masks that keep every offset.

    The per-line lists, the comment mask and the Python continuation flags are needed only while the
    file itself is analysed; release() drops them, so a large repository never holds them for every
    file at once. The text and the code mask stay for the repository-wide steps (calls, constants).
    """

    __slots__ = ("info", "path", "lang", "kind", "is_test", "raw", "text", "n", "starts",
                 "code", "comm", "opens", "namespaces", "_lines", "_code_lines")

    def __init__(self, info: FileInfo, raw: str):
        self.info = info
        self.path = info.path
        self.lang = info.language or "other"
        self.kind = info.kind
        self.is_test = info.kind == "test"
        self.raw = raw
        self.text = (" " + raw[1:]) if raw.startswith("\ufeff") else raw
        self.n = info.lines                   # the harness count (same as len(_harness_lines(raw)))
        self.starts = _line_starts(self.text)
        self.code: Optional[str] = None       # comments and string contents blanked, "\r" -> " "
        self.comm: Optional[str] = None       # comment text only
        self.opens: Optional[bytearray] = None  # Python: line i (0-based) starts inside brackets/strings
        self.namespaces: Set[str] = set()
        self._lines: Optional[List[str]] = None
        self._code_lines: Optional[List[str]] = None

    @property
    def lines(self) -> List[str]:
        """The harness lines of the raw text (split on "\\n", one trailing "" dropped)."""
        if self._lines is None:
            self._lines = _harness_lines(self.raw)
        return self._lines

    def release(self) -> None:
        self._lines = self._code_lines = None
        self.comm = None
        self.opens = None

    def line_of(self, pos: int) -> int:
        """1-based line of an offset, clamped into the file."""
        line = bisect.bisect_right(self.starts, pos)
        return min(max(line, 1), max(self.n, 1))

    def code_lines(self) -> List[str]:
        if self._code_lines is None:
            self._code_lines = (self.code or "").split("\n")
        return self._code_lines

    def span_text(self, start: int, end: int) -> str:
        """Lines start..end (1-based, inclusive) joined with "\\n", each without its trailing "\\r"."""
        a = self.starts[start - 1]
        b = self.starts[end] - 1 if end < len(self.starts) else len(self.raw)
        text = self.raw[a:b].replace("\r\n", "\n")
        return text[:-1] if text.endswith("\r") else text


def _open(opens: Optional[bytearray], index: int) -> bool:
    return bool(opens) and 0 <= index < len(opens) and bool(opens[index])


# ========================================================================================== masking

_QUOTE_RE: Dict[Tuple[str, bool], "re.Pattern[str]"] = {}
_DELIM_RE: Dict[str, "re.Pattern[str]"] = {}


def _scan_quoted(text: str, i: int, q: str, escapes: bool = True, multiline: bool = False,
                 doubled: bool = False) -> Tuple[int, bool]:
    """Scan a quoted literal whose opening quote is at `i`. Returns (end, closed); `end` is just past
    the closing quote, or at the line break / end of text when the literal is not closed."""
    key = (q, escapes)
    pat = _QUOTE_RE.get(key)
    if pat is None:
        pat = re.compile((r"\\[\s\S]|" if escapes else "") + re.escape(q) + r"|\n")
        _QUOTE_RE[key] = pat
    j = i + 1
    n = len(text)
    while True:
        m = pat.search(text, j)
        if m is None:
            return n, False
        tok = m.group()
        if tok == "\n":
            if multiline:
                j = m.end()
                continue
            return m.start(), False
        if tok == q:
            if doubled and text.startswith(q, m.end()):
                j = m.end() + len(q)
                continue
            return m.end(), True
        j = m.end()


def _scan_delim(text: str, j: int, delim: str, escapes: bool) -> Tuple[int, bool]:
    """Find the closing `delim` of a multi-line literal whose content starts at `j`."""
    if not escapes:
        k = text.find(delim, j)
        return (k + len(delim), True) if k >= 0 else (len(text), False)
    pat = _DELIM_RE.get(delim)
    if pat is None:
        pat = re.compile(r"\\[\s\S]|" + re.escape(delim))
        _DELIM_RE[delim] = pat
    while True:
        m = pat.search(text, j)
        if m is None:
            return len(text), False
        if m.group() == delim:
            return m.end(), True
        j = m.end()


# One Python token per match: a comment, a triple-quoted string (groups 1, 2) or a one-line string.
# Unterminated strings stop at the end of the line (one-line) or of the text (triple-quoted). Every
# alternative starts with a literal character, which lets the regex engine skip ordinary code fast.
_PY_LEX = re.compile(r"#[^\n]*"
                     r"|\"(\"\"(?:\\[\s\S]|[^\\])*?(?:\"\"\"|\Z))"
                     r"|'(''(?:\\[\s\S]|[^\\])*?(?:'''|\Z))"
                     r"|\"(?:\\[\s\S]|[^\"\\\n])*(?:\"|(?=\n)|\Z)"
                     r"|'(?:\\[\s\S]|[^'\\\n])*(?:'|(?=\n)|\Z)")
_NOT_BRACKET = re.compile(r"[^()\[\]{}\n]+")
_BRACKET_FOLD = str.maketrans("[{]}", "(())")
_LINE_CONTINUATION = re.compile(r"\\[ \t]*(?=\n)")


def _splice(text: str, other: str, ranges: List[Tuple[int, int]]) -> str:
    """`text` with the (sorted, disjoint) ranges replaced by the same ranges of `other`."""
    if not ranges:
        return text
    parts: List[str] = []
    pos = 0
    for a, b in ranges:
        if a > pos:
            parts.append(text[pos:a])
        parts.append(other[a:b])
        pos = b
    parts.append(text[pos:])
    return "".join(parts)


def _masks(text: str, blanks: List[Tuple[int, int]], comments: List[Tuple[int, int]]) -> Tuple[str, str]:
    """(code, comments): `code` has the blank ranges blanked, `comments` keeps only the comment ranges."""
    blank = _blank(text)
    code = _splice(text, blank, blanks).replace("\r", " ")
    comm = _splice(blank, text, comments).replace("\r", " ")
    return code, comm


def _mask_python(text: str, starts: Sequence[int]) -> Tuple[str, str, bytearray]:
    """(code, comments, opens) for Python source. opens[i] is True when line i (0-based) starts inside
    an open bracket or a string, or follows a backslash continuation."""
    blanks: List[Tuple[int, int]] = []
    comments: List[Tuple[int, int]] = []
    multiline: List[Tuple[int, int]] = []
    for m in _PY_LEX.finditer(text):
        a, b = m.span()
        tok = m.group()
        first = tok[0]
        if first == "#":
            blanks.append((a, b))
            comments.append((a, b))
            continue
        qlen = 3 if tok.startswith(first * 3) and m.lastindex in (1, 2) else 1
        closed = len(tok) >= 2 * qlen and tok.endswith(first * qlen)
        body_end = b - qlen if closed else b
        if body_end > a + qlen:
            blanks.append((a + qlen, body_end))
        if text.find("\n", a, b) >= 0:
            multiline.append((a, b))
    code, comm = _masks(text, blanks, comments)
    # Bracket depth at each line start, from the brackets alone (folded to "(" and ")").
    folded = _NOT_BRACKET.sub("", code).translate(_BRACKET_FOLD).split("\n")
    opens = bytearray(len(folded) + 1)
    depth = 0
    for k, line in enumerate(folded):
        if depth > 0:
            opens[k] = 1
        if line:
            depth = max(0, depth + len(line) - 2 * line.count(")"))
    for m in _LINE_CONTINUATION.finditer(code):
        k = bisect.bisect_right(starts, m.start())   # index of the next line
        if k < len(opens):
            opens[k] = 1
    for a, b in multiline:
        first = bisect.bisect_right(starts, a) - 1
        last = min(bisect.bisect_right(starts, max(a, b - 1)) - 1, len(opens) - 1)
        for k in range(first + 1, last + 1):
            opens[k] = 1
    return code, comm, opens


_FAMILY = {"javascript": "js", "typescript": "js", "c": "c", "cpp": "c", "java": "java", "kotlin": "java",
           "csharp": "cs", "go": "go", "rust": "rust", "php": "php", "swift": "swift", "css": "css",
           "sql": "sql"}
# Characters that may start a comment or a literal (one character class, so the regex engine can
# skip ordinary code quickly); the token itself is resolved in _Masker._resolve.
_TOKENS = {
    "js": re.compile(r"[\"'`/]"),
    "c": re.compile(r"[\"'/]"),
    "java": re.compile(r"[\"'/]"),
    "cs": re.compile(r"[\"'/@$]"),
    "go": re.compile(r"[\"'`/]"),
    "rust": re.compile(r"[\"'/]"),
    "php": re.compile(r"[\"'/#]"),
    "swift": re.compile(r"[\"/]"),
    "css": re.compile(r"[\"'/]"),
    "sql": re.compile(r"[\"'/-]"),
}
_TOKENS_IN_TEMPLATE = re.compile(r"[\"'`/{}]")   # JS inside ${...}: braces are tracked too
_CS_PREFIX = re.compile(r"[@$]+\"")
_TEMPLATE_STOP = re.compile(r"\\[\s\S]|`|\$\{")
_REGEX_WORDS = frozenset("return typeof instanceof in of new delete void throw case do else yield await".split())
_REGEX_BEFORE = frozenset("(,=:[!&|?{};+-*%<>~^")


class _Masker(object):
    """Find the comments and string contents of C-like source; they are blanked in the code mask."""

    def __init__(self, text: str, lang: str):
        self.text = text
        self.n = len(text)
        self.fam = _FAMILY.get(lang, "c")
        self.blanks: List[Tuple[int, int]] = []
        self.comments: List[Tuple[int, int]] = []
        self.tmpl: List[int] = []   # JS: brace depth inside each open ${...}

    def run(self) -> Tuple[str, str]:
        text, n = self.text, self.n
        plain = _TOKENS[self.fam]
        pos = 0
        while pos < n:
            m = (_TOKENS_IN_TEMPLATE if self.tmpl else plain).search(text, pos)
            if m is None:
                break
            i = m.start()
            tok = self._resolve(i)
            pos = i + 1 if tok is None else max(self._token(i, tok), i + 1)
        return _masks(text, self.blanks, self.comments)

    def _resolve(self, i: int) -> Optional[str]:
        """The token starting at `i`, or None when the character starts nothing special here."""
        text, fam = self.text, self.fam
        ch = text[i]
        nxt = text[i + 1:i + 2]
        if ch == "/":
            if nxt == "/" and fam != "css":
                return "//"
            if nxt == "*":
                return "/*"
            return "/" if fam == "js" else None
        if ch == "-":
            return "--" if nxt == "-" else None
        if ch == '"' and fam in ("java", "cs", "swift") and text.startswith('"""', i):
            return '"""'
        if ch in "@$":
            m = _CS_PREFIX.match(text, i)
            return m.group() if m else None
        return ch

    # -- ranges -----------------------------------------------------------------------------------

    def _blank(self, a: int, b: int) -> None:
        if b > a:
            self.blanks.append((a, b))

    def _comment(self, a: int, b: int) -> int:
        if b > a:
            self.blanks.append((a, b))
            self.comments.append((a, b))
        return b

    def _delims(self, a: int, b: int) -> None:
        """Blank the characters of a string delimiter other than the quotes themselves."""
        text = self.text
        k = a
        while k < b:
            if text[k] in "\"'`":
                k += 1
                continue
            j = k
            while j < b and text[j] not in "\"'`":
                j += 1
            self._blank(k, j)
            k = j

    def _string(self, i: int, open_len: int, end: int, closed: bool, close_len: int) -> int:
        body_start = i + open_len
        body_end = max(body_start, end - close_len if closed else end)
        self._delims(i, body_start)
        self._blank(body_start, body_end)
        if closed:
            self._delims(body_end, end)
        return end

    # -- tokens -----------------------------------------------------------------------------------

    def _token(self, i: int, tok: str) -> int:
        text, fam = self.text, self.fam
        if tok in ("//", "--") or (tok == "#" and fam == "php"):
            j = text.find("\n", i)
            return self._comment(i, self.n if j < 0 else j)
        if tok == "/*":
            j = text.find("*/", i + 2)
            return self._comment(i, self.n if j < 0 else j + 2)
        if fam == "js":
            if tok == "/":
                return self._slash(i)
            if tok == "{":
                self.tmpl[-1] += 1
                return i + 1
            if tok == "}":
                if self.tmpl[-1] == 0:
                    self.tmpl.pop()
                    self._blank(i, i + 1)
                    return self._template(i + 1)
                self.tmpl[-1] -= 1
                return i + 1
            if tok == "`":
                return self._template(i + 1)
        if fam == "go" and tok == "`":
            j = text.find("`", i + 1)
            return self._string(i, 1, j + 1 if j >= 0 else self.n, j >= 0, 1)
        if tok == '"""':
            end, closed = _scan_delim(text, i + 3, '"""', escapes=fam in ("java", "swift"))
            return self._string(i, 3, end, closed, 3)
        if fam == "cs" and tok.endswith('"') and "@" in tok:
            end, closed = _scan_quoted(text, i + len(tok) - 1, '"', escapes=False, multiline=True, doubled=True)
            return self._string(i, len(tok), end, closed, 1)
        if tok == "'":
            return self._apostrophe(i)
        quote = i + len(tok) - 1
        if fam == "c":
            done = self._cpp_raw(quote)
            if done:
                return done
        if fam == "rust":
            done = self._rust_raw(quote)
            if done:
                return done
        end, closed = _scan_quoted(text, quote, '"', escapes=True, multiline=fam in ("php", "sql"),
                                   doubled=fam == "sql")
        return self._string(i, len(tok), end, closed, 1)

    def _apostrophe(self, i: int) -> int:
        fam, text = self.fam, self.text
        if fam in ("js", "php", "css", "sql"):
            end, closed = _scan_quoted(text, i, "'", escapes=True, multiline=fam in ("php", "sql"),
                                       doubled=fam == "sql")
            return self._string(i, 1, end, closed, 1)
        if fam == "c" and _digit_separator(text, i):
            return i + 1
        if fam == "rust" and not _rust_char(text, i):
            return i + 1
        end, closed = _scan_quoted(text, i, "'", escapes=True, multiline=False)
        if not closed or end - i > 12:   # not a plausible character literal: leave the quote as code
            return i + 1
        return self._string(i, 1, end, closed, 1)

    def _previous(self, i: int) -> Tuple[str, str]:
        """Last significant code character before `i` (comments skipped) and the word ending there."""
        text, comments = self.text, self.comments
        k = i - 1
        r = len(comments) - 1
        while k >= 0:
            if text[k].isspace():
                k -= 1
                continue
            while r >= 0 and comments[r][0] > k:
                r -= 1
            if r >= 0 and comments[r][1] > k:
                k = comments[r][0] - 1
                r -= 1
                continue
            break
        if k < 0:
            return "", ""
        ch = text[k]
        if not _is_ident_char(ch):
            return ch, ""
        j = k
        while j >= 0 and _is_ident_char(text[j]):
            j -= 1
        return ch, text[j + 1:k + 1]

    def _slash(self, i: int) -> int:
        last, word = self._previous(i)
        if last == "" or last in _REGEX_BEFORE or (bool(word) and word in _REGEX_WORDS):
            end = _scan_js_regex(self.text, i)
            if end > 0:
                self._blank(i + 1, end - 1)
                return end
        return i + 1

    def _template(self, j: int) -> int:
        text = self.text
        k = j
        while True:
            m = _TEMPLATE_STOP.search(text, k)
            if m is None:
                self._blank(j, self.n)
                return self.n
            tok = m.group()
            if tok.startswith("\\"):
                k = m.end()
                continue
            if tok == "`":
                self._blank(j, m.start())
                return m.end()
            self._blank(j, m.end())   # the template text and its "${"
            self.tmpl.append(0)
            return m.end()

    def _cpp_raw(self, q: int) -> int:
        text = self.text
        if q < 1 or text[q - 1] != "R":
            return 0
        k = q - 2
        while k >= 0 and text[k] in "u8LU":
            k -= 1
        if k >= 0 and _is_ident_char(text[k]):
            return 0
        paren = text.find("(", q + 1, q + 19)
        if paren < 0:
            return 0
        delim = text[q + 1:paren]
        if any(c in delim for c in ' ()\\\t\n"'):
            return 0
        close = text.find(")" + delim + '"', paren + 1)
        if close < 0:
            return self._string(q, paren - q + 1, self.n, False, 0)
        return self._string(q, paren - q + 1, close + len(delim) + 2, True, len(delim) + 2)

    def _rust_raw(self, q: int) -> int:
        text = self.text
        k = q - 1
        hashes = 0
        while k >= 0 and text[k] == "#":
            hashes += 1
            k -= 1
        if k < 0 or text[k] != "r":
            return 0
        if k >= 1 and _is_ident_char(text[k - 1]) and text[k - 1] != "b":
            return 0
        closer = '"' + "#" * hashes
        close = text.find(closer, q + 1)
        if close < 0:
            return self._string(q, 1, self.n, False, 0)
        return self._string(q, 1, close + len(closer), True, len(closer))


def _digit_separator(text: str, i: int) -> bool:
    """C++14 digit separator (1'000'000), not a character literal."""
    k = i - 1
    while k >= 0 and (text[k].isalnum() or text[k] in "_.'"):
        k -= 1
    start = k + 1
    return start < i and text[start].isdigit() and i + 1 < len(text) and text[i + 1].isalnum()


def _rust_char(text: str, i: int) -> bool:
    """A Rust character literal ('a', '\\n'), not a lifetime ('a)."""
    return text[i + 1:i + 2] == "\\" or text[i + 2:i + 3] == "'"


def _scan_js_regex(text: str, i: int) -> int:
    """End (exclusive) of a regular expression literal starting at `i`, or -1 when it is a division."""
    j = i + 1
    n = len(text)
    in_class = False
    if j < n and text[j] in "*/":
        return -1
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "\n":
            return -1
        if in_class:
            if ch == "]":
                in_class = False
        elif ch == "[":
            in_class = True
        elif ch == "/":
            return j + 1
        j += 1
    return -1


_HASH_LANGS = frozenset(("shell", "ruby", "makefile", "dockerfile", "yaml", "toml"))
_HASH_TOKEN = re.compile(r"[#'\"]")


def _mask_hash(text: str, lang: str) -> Tuple[str, str]:
    """Masks for languages with '#' comments (shell, Ruby, Makefile, Dockerfile, YAML, TOML)."""
    n = len(text)
    blanks: List[Tuple[int, int]] = []
    comments: List[Tuple[int, int]] = []
    multiline = lang in ("shell", "ruby")
    pos = 0
    while pos < n:
        m = _HASH_TOKEN.search(text, pos)
        if m is None:
            break
        i = m.start()
        ch = text[i]
        if ch == "#":
            if i == 0 or text[i - 1] in " \t\n;|&(":
                j = text.find("\n", i)
                j = n if j < 0 else j
                blanks.append((i, j))
                comments.append((i, j))
                pos = j
            else:
                pos = i + 1
            continue
        if ch == "'" and i > 0 and text[i - 1].isalnum():   # an apostrophe inside a word ("don't")
            pos = i + 1
            continue
        end, closed = _scan_quoted(text, i, ch, escapes=not (lang == "shell" and ch == "'"), multiline=multiline)
        body_end = end - 1 if closed else end
        if body_end > i + 1:
            blanks.append((i + 1, body_end))
        pos = max(end, i + 1)
    return _masks(text, blanks, comments)


def _mask_markup(text: str) -> Tuple[str, str]:
    """Masks for HTML, XML and Markdown: only <!-- --> comments are recognised."""
    n = len(text)
    ranges: List[Tuple[int, int]] = []
    pos = 0
    while pos < n:
        i = text.find("<!--", pos)
        if i < 0:
            break
        j = text.find("-->", i + 4)
        j = n if j < 0 else j + 3
        ranges.append((i, j))
        pos = j
    return _masks(text, ranges, ranges)


def _prepare(src: _Src) -> None:
    """Compute the masks of a source file (no-op for languages without a scanner)."""
    lang = src.lang
    try:
        if lang == "python":
            code, comm, opens = _mask_python(src.text, src.starts)
            src.opens = opens
        elif lang in _FAMILY:
            code, comm = _Masker(src.text, lang).run()
        elif lang in _HASH_LANGS:
            code, comm = _mask_hash(src.text, lang)
        elif lang in ("html", "xml", "markdown"):
            code, comm = _mask_markup(src.text)
        else:
            return
        if len(code) != len(src.text) or len(comm) != len(src.text):
            raise ValueError("mask length mismatch")
        src.code, src.comm = code, comm
    except Exception as exc:  # a scanner bug must not stop the analysis of the repository
        src.code = src.comm = src.opens = None
        _LAST_ERRORS.append((src.path, "mask: %r" % (exc,)))


# ========================================================================================== symbols


class _Sym(object):
    """A definition found in one file, before conversion to model.Symbol."""

    __slots__ = ("name", "kind", "start_line", "end_line", "sig", "container", "name_pos",
                 "body_start", "body_end", "test_case", "annotated", "qualified")

    def __init__(self, name: str, kind: str, start_line: int, end_line: int, sig: str,
                 container: Optional[str] = None, name_pos: int = -1, body_start: int = 0,
                 body_end: int = -1, test_case: bool = False, annotated: bool = False,
                 qualified: bool = False):
        self.name = name
        self.kind = kind
        self.start_line = start_line
        self.end_line = max(start_line, end_line)
        self.sig = sig
        self.container = container
        self.name_pos = name_pos
        self.body_start = body_start
        self.body_end = body_end
        self.test_case = test_case
        self.annotated = annotated
        self.qualified = qualified


def _signature(src: _Src, start: int, end: int) -> str:
    """Whitespace-normalized definition text from `start` to `end`, comments removed, <= 200 chars."""
    end = min(max(end, start), start + 1000, len(src.text))
    raw = src.text[start:end]
    if src.comm is not None:
        comm = src.comm[start:end]
        if comm.strip():
            raw = "".join(ch if c == " " or ch == "\n" else " " for ch, c in zip(raw, comm))
    sig = textutil.normalize_space(raw.replace("\r", " "))
    return sig[:200].rstrip()


def _mk(src: _Src, name: str, kind: str, decl_start: int, name_pos: int, sig_end: int,
        body_start: int, body_end: int, container: Optional[str] = None, **flags) -> _Sym:
    start_line = src.line_of(decl_start)
    end_line = src.line_of(max(body_end, decl_start))
    return _Sym(name, kind, start_line, end_line, _signature(src, decl_start, sig_end), container,
                name_pos, body_start, body_end, **flags)


def _symbols_for(src: _Src) -> List[_Sym]:
    lang = src.lang
    if src.code is None:
        return []
    if lang == "python":
        return _py_symbols(src)
    if lang in ("javascript", "typescript"):
        return _js_symbols(src)
    if lang in ("java", "csharp"):
        return _java_symbols(src)
    if lang in ("c", "cpp"):
        return _c_symbols(src)
    if lang in _KW_SPECS:
        return _kw_symbols(src)
    if lang == "ruby":
        return _ruby_symbols(src)
    return []


# ------------------------------------------------------------------------------------------ python

_PY_DEF = re.compile(r"(?m)^[ \t]*(async[ \t]+)?(def|class)[ \t]+([A-Za-z_]\w*)")
_PY_HEADER_TOK = re.compile(r"[()\[\]{}:\n]")
_PY_MAIN = re.compile(r"""^if[ \t]+(?:__name__[ \t]*==[ \t]*(['"])__main__\1|(['"])__main__\2[ \t]*==[ \t]*__name__)"""
                      r"""[ \t]*:""")


def _indent(line: str) -> int:
    width = 0
    for ch in line:
        if ch == " ":
            width += 1
        elif ch == "\t":
            width = (width // 8 + 1) * 8
        elif ch == "\f":
            width = 0
        else:
            break
    return width


def _py_header_end(code: str, pos: int, limit: int = 5000) -> int:
    """Offset of the ':' that ends a def/class/if header starting before `pos`, or -1."""
    depth = 0
    for m in _PY_HEADER_TOK.finditer(code, pos, min(len(code), pos + limit)):
        ch = m.group()
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            if code[m.start() + 1:m.start() + 2] == "=":
                continue
            return m.start()
        elif ch == "\n" and depth == 0:
            k = m.start() - 1
            while k >= pos and code[k] in " \t":
                k -= 1
            if k < pos or code[k] != "\\":
                return -1
    return -1


def _py_block_end(src: _Src, colon: int, indent: int) -> int:
    """1-based last line of the block whose header ends with the ':' at offset `colon`.

    The block is every following line indented deeper than the header, plus the continuation lines
    of its statements (open brackets, multi-line strings); blank and comment-only lines never end it.
    """
    code_lines, raw_lines, n = src.code_lines(), src.lines, src.n
    opens = src.opens or []
    n_opens, n_code = len(opens), len(code_lines)
    ci = src.line_of(colon) - 1
    rest = code_lines[ci][colon - src.starts[ci] + 1:] if ci < n_code else ""
    end = ci
    j = ci + 1
    if rest.strip():   # one-line body: only its continuation lines follow
        while j < n and j < n_opens and opens[j]:
            if raw_lines[j].strip():
                end = j
            j += 1
        return end + 1
    while j < n:
        if j < n_opens and opens[j]:
            if raw_lines[j].strip():
                end = j
        elif j < n_code and code_lines[j].strip():
            if _indent(raw_lines[j]) <= indent:
                break
            end = j
        j += 1
    return end + 1


def _py_symbols(src: _Src) -> List[_Sym]:
    code = src.code or ""
    code_lines = src.code_lines()
    out: List[_Sym] = []
    stack: List[list] = []   # [indent, kind, name, end_line]
    # Strings are blanked in the mask, so a `def`/`class` at a line start is always a real definition.
    for m in _PY_DEF.finditer(code):
        i = src.line_of(m.start()) - 1
        if i >= src.n or i >= len(code_lines):
            continue
        kw, name = m.group(2), m.group(3)
        indent = _indent(src.lines[i])
        decl = m.start(1) if m.group(1) else m.start(2)
        colon = _py_header_end(code, m.end())
        if colon < 0:
            continue
        end_line = _py_block_end(src, colon, indent)
        while stack and (stack[-1][3] < i + 1 or stack[-1][0] >= indent):
            stack.pop()
        parent = stack[-1] if stack else None
        if kw == "class":
            kind = "class"
        elif parent is not None and parent[1] == "class":
            kind = "method"
        else:
            kind = "function"
        container = next((s[2] for s in reversed(stack) if s[1] == "class"), None)
        last = end_line - 1
        body_end = src.starts[last] + len(code_lines[last]) if last < len(code_lines) else len(src.code)
        out.append(_Sym(name, kind, i + 1, end_line, _signature(src, decl, colon + 1), container,
                        m.start(3), colon + 1, body_end))
        stack.append([indent, kind, name, end_line])
    return out


# ------------------------------------------------------------------------------ javascript / typescript

_JS_KEYWORDS = frozenset("""if for while switch catch return function typeof new await yield with do else try
super import export delete void throw case in of instanceof constructor_ let var const class""".split())
_JS_CLASS = re.compile(r"(?<![\w$.])(?:(?:export|default|abstract|declare)\s+)*(class|interface|enum)\s+"
                       r"([A-Za-z_$][\w$]*)")
_JS_VAR = re.compile(r"(?<![\w$.])(?:const|let|var)[ \t]+([A-Za-z_$][\w$]*)[ \t]*(?::[^=;\n]{1,120}?)?"
                     r"=(?![=>])[ \t]*")
_JS_PROP = re.compile(r"(?:(?<=[;{}\n])|^)[ \t]*((?:[A-Za-z_$][\w$]*[ \t]*\.[ \t]*)+)([A-Za-z_$][\w$]*)[ \t]*"
                      r"=(?![=>])[ \t]*", re.M)
_JS_METHOD = re.compile(r"(?:(?<=[;{}\n])|^)[ \t]*((?:(?:static|async|get|set|public|private|protected|readonly|"
                        r"abstract|override|declare|accessor)[ \t]+)*)(\*[ \t]*)?(#?[A-Za-z_$][\w$]*)[ \t]*\??[ \t]*"
                        r"(?:<[^>(){};\n]*>)?[ \t]*\(", re.M)
_JS_FIELD = re.compile(r"(?:(?<=[;{}\n])|^)[ \t]*(?:(?:static|public|private|protected|readonly|override)[ \t]+)*"
                       r"(#?[A-Za-z_$][\w$]*)[ \t]*[?!]?[ \t]*(?::[^=;\n]{1,120}?)?=(?![=>])[ \t]*", re.M)
_JS_OBJ = re.compile(r"(?:(?<=[{,\n])|^)[ \t]*([A-Za-z_$][\w$]*)[ \t]*:[ \t]*", re.M)
_JS_FUNC = re.compile(r"(?<![\w$.])function\b[ \t]*\*?[ \t]*([A-Za-z_$][\w$]*)?[ \t]*(?:<[^>()]*>)?[ \t]*\(")
_JS_TEST = re.compile(r"(?<![\w$.])(?:test|it)(?:\.(?:only|skip|todo|concurrent|failing))?[ \t]*\([ \t\r\n]*"
                      r"(['\"`])")
_JS_MAIN = re.compile(r"(?<![\w$.])if\s*\(\s*(?:require\.main\s*===?\s*module|module\s*===?\s*require\.main|"
                      r"import\.meta\.main)\s*\)\s*\{")
_IDENT_AT = re.compile(r"[A-Za-z_$][\w$]*")


def _js_after_params(code: str, rp: int, pairs: Dict[int, int]) -> int:
    """Body '{' after a parameter list (an optional TypeScript return type is skipped), or -1."""
    n = len(code)
    r = _skip_ws(code, rp + 1)
    if r < n and code[r] == ":":
        k = _skip_ws(code, r + 1)
        if k < n and code[k] == "{":
            close = pairs.get(k, -1)
            if close < 0:
                return -1
            k = close + 1
        depth = 0
        stop = min(n, k + 300)
        while k < stop:
            ch = code[k]
            if ch in "(<[":
                depth += 1
            elif ch in ")>]":
                depth -= 1
            elif ch == "{" and depth <= 0:
                return k
            elif ch in ";=" and depth <= 0:
                return -1
            k += 1
        return -1
    return r if r < n and code[r] == "{" else -1


def _js_type_to_arrow(code: str, k: int) -> int:
    """Position of '=>' after a TypeScript return type that starts at `k`, or -1."""
    depth = 0
    stop = min(len(code), k + 300)
    while k < stop:
        if code.startswith("=>", k) and depth <= 0:
            return k
        ch = code[k]
        if ch in "(<[{":
            depth += 1
        elif ch in ")>]}":
            depth -= 1
        elif ch == ";" and depth <= 0:
            return -1
        k += 1
    return -1


def _js_fn_value(code: str, p: int, pairs: Dict[int, int]) -> Optional[Tuple[int, int, int, int]]:
    """If the value at `p` is a function (expression or arrow): (body_start, body_brace or -1,
    end, signature_end); else None."""
    n = len(code)
    q = _skip_ws(code, p)
    if code.startswith("async", q) and not _is_ident_char(code[q + 5:q + 6] or " "):
        q = _skip_ws(code, q + 5)
    if code.startswith("function", q) and not _is_ident_char(code[q + 8:q + 9] or " "):
        lp = code.find("(", q + 8, q + 200)
        rp = _match(code, lp)
        if rp < 0:
            return None
        b = _js_after_params(code, rp, pairs)
        if b < 0:
            return None
        return b, b, pairs.get(b, n - 1), b
    if q < n and code[q] == "<":
        gt = _match_angle(code, q)
        if gt < 0:
            return None
        q = _skip_ws(code, gt + 1)
    if q < n and code[q] == "(":
        rp = _match(code, q)
        if rp < 0:
            return None
        r = _skip_ws(code, rp + 1)
        if r < n and code[r] == ":":
            r = _js_type_to_arrow(code, r + 1)
            if r < 0:
                return None
    else:
        m = _IDENT_AT.match(code, q)
        if not m:
            return None
        r = _skip_ws(code, m.end())
    if not code.startswith("=>", r):
        return None
    b = _skip_ws(code, r + 2)
    if b < n and code[b] == "{":
        return b, b, pairs.get(b, n - 1), r + 2
    return b, -1, _expr_end(code, b), r + 2


def _js_decl_start(code: str, pos: int) -> int:
    """Start of `export`/`async`/... words just before a declaration on the same line."""
    line_start = max(code.rfind("\n", max(0, pos - 80), pos) + 1, pos - 80)
    m = re.search(r"(?:(?:export|default|async|declare)\s+)+$", code[line_start:pos])
    return line_start + m.start() if m else pos


def _prev_sig(code: str, pos: int) -> str:
    k = pos - 1
    while k >= 0 and code[k].isspace():
        k -= 1
    return code[k] if k >= 0 else ""


def _js_symbols(src: _Src) -> List[_Sym]:
    code = src.code or ""
    text = src.text
    ts = src.lang == "typescript"
    n = len(code)
    pairs = _brace_pairs(code)
    scope: Dict[int, Tuple[str, Optional[str]]] = {}

    def stream(pattern: "re.Pattern[str]", order: int, typ: str, group: int = 0):
        # (position, order, type, match) in position order; consumed lazily, never held as one list
        for m in pattern.finditer(code):
            if typ != "func" or m.group(1):
                yield (m.start(group), order, typ, m)

    cands = heapq.merge(stream(_JS_CLASS, 0, "class"), stream(_JS_VAR, 1, "var"), stream(_JS_PROP, 2, "prop", 1),
                        stream(_JS_METHOD, 3, "method", 3), stream(_JS_FIELD, 4, "field", 1),
                        stream(_JS_OBJ, 5, "obj", 1), stream(_JS_FUNC, 6, "func"), stream(_JS_TEST, 7, "test"),
                        key=lambda c: (c[0], c[1]))
    out: List[_Sym] = []
    claimed: Set[int] = set()

    def container_of(stack: List[int]) -> Optional[str]:
        for b in reversed(stack):
            sk = scope.get(b)
            if sk and sk[0] == "class":
                return sk[1]
        return None

    def top_kind(stack: List[int]) -> str:
        if not stack:
            return "top"
        return scope.get(stack[-1], ("other", None))[0]

    def claim(body: int) -> bool:
        if body < 0:
            return True
        if body in claimed:
            return False
        claimed.add(body)
        scope[body] = ("func", None)
        return True

    def visit(cand: tuple, stack: List[int]) -> None:
        pos, _order, typ, m = cand
        if typ == "class":
            kw, name = m.group(1), m.group(2)
            if (kw != "class" and not ts) or name in ("extends", "implements"):
                return
            b = _find_body_brace(code, m.end(), 600)
            if b < 0:
                return
            scope[b] = ("class" if kw == "class" else "iface", name)
            kind = {"class": "class", "interface": "interface", "enum": "enum"}[kw]
            out.append(_mk(src, name, kind, m.start(), m.start(2), b, b, pairs.get(b, n - 1), container_of(stack)))
            return
        if typ in ("var", "prop", "field", "obj"):
            name = (m.group(2) if typ == "prop" else m.group(1)).lstrip("#")
            tk = top_kind(stack)
            if typ == "field" and tk != "class":
                return
            if typ == "obj" and (tk in ("class", "iface") or _prev_sig(code, m.start(1)) not in "{,"):
                return
            if typ == "prop" and name in ("exports", "prototype"):
                return
            value = _js_fn_value(code, m.end(), pairs)
            if value is None:
                return
            body_start, brace, end, sig_end = value
            if typ == "obj" and ts and brace < 0:
                return
            if not claim(brace):
                return
            kind, container = "function", container_of(stack)
            if typ == "field":
                kind = "method"
            elif typ == "prop":
                chain = re.sub(r"\s+", "", m.group(1))
                proto = re.search(r"([A-Za-z_$][\w$]*)\.prototype\.$", chain)
                if proto:
                    kind, container = "method", proto.group(1)
            start = m.start() if typ == "var" else m.start(1)
            if typ == "var":
                start = _js_decl_start(code, start)
            name_pos = m.start(2) if typ == "prop" else m.start(1)
            if code.startswith("#", name_pos):
                name_pos += 1
            out.append(_mk(src, name, kind, _skip_ws(code, start), name_pos, sig_end, body_start, end, container))
            return
        if typ == "method":
            name = m.group(3).lstrip("#")
            if name in _JS_KEYWORDS:
                return
            tk = top_kind(stack)
            if tk == "iface":
                return
            if tk != "class" and _prev_sig(code, _skip_ws(code, m.start())) not in "{,":
                return
            lp = m.end() - 1
            rp = _match(code, lp)
            if rp < 0:
                return
            b = _js_after_params(code, rp, pairs)
            if b < 0 or not claim(b):
                return
            if tk == "class":
                kind, container = "method", scope[stack[-1]][1]
            else:
                kind, container = "function", container_of(stack)
            name_pos = m.start(3) + (1 if code.startswith("#", m.start(3)) else 0)
            out.append(_mk(src, name, kind, _skip_ws(code, m.start()), name_pos, b, b, pairs.get(b, n - 1),
                           container))
            return
        if typ == "func":
            lp = m.end() - 1
            rp = _match(code, lp)
            if rp < 0:
                return
            b = _js_after_params(code, rp, pairs)
            if b < 0 or not claim(b):
                return
            out.append(_mk(src, m.group(1), "function", _js_decl_start(code, m.start()), m.start(1), b, b,
                           pairs.get(b, n - 1), container_of(stack)))
            return
        if typ == "test":
            quote = m.group(1)
            q = m.end() - 1
            close = code.find(quote, q + 1)
            if close < 0:
                return
            name = _test_name(text[q + 1:close])
            if not name:
                return
            lp = code.find("(", m.start())
            rp = _match(code, lp, limit=200000)   # test bodies do not overlap: linear in total
            end = rp if rp >= 0 else close
            line_end = code.find("\n", m.start())
            out.append(_mk(src, name, "function", m.start(), -1, line_end if line_end >= 0 else n, close + 1, end,
                           None, test_case=True))

    _sweep(code, cands, visit)
    return out


# ------------------------------------------------------------------------------------------ java / c#

_JAVA_TYPE = re.compile(r"(?<![\w$.])(@interface|class|interface|enum|record|struct)\s+([A-Za-z_$][\w$]*)")
_CS_NAMESPACE = re.compile(r"(?<![\w$.])namespace\s+[\w.]+\s*\{")
_JAVA_CAND = re.compile(r"(?<![\w$.@])([A-Za-z_$][\w$]*)\s*(?:<[^<>(){};=]*(?:<[^<>(){};=]*>[^<>(){};=]*)*>\s*)?\(")
_JAVA_ANNOT = re.compile(r"@[\w$.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?")
_CS_ATTR = re.compile(r"\[[^\[\]]*\]")
_JAVA_TEST_ANNOT = re.compile(r"@(?:[\w.]*\.)?(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b|"
                              r"\[\s*(?:Test|TestMethod|Fact|Theory|TestCase)\b")
_JAVA_PREFIX_OK = re.compile(r"[\w$\s.\[\]?]*\Z")
_JAVA_NOT_METHOD = frozenset("""if for while switch catch synchronized return new throw super this assert try else
do case default foreach using lock fixed checked unchecked typeof sizeof nameof await yield when""".split())
_JAVA_STATEMENT = frozenset("return new throw else case assert yield do break continue goto import package".split())
_CS_STATEMENT = frozenset("return throw else case yield await goto using namespace var".split())
_JAVA_MODIFIERS = frozenset("""public protected private static final abstract synchronized native default
strictfp transient volatile sealed""".split())
_CS_MODIFIERS = frozenset("""public protected private internal static readonly virtual override abstract sealed
async extern unsafe new partial const volatile implicit explicit fixed""".split())
_JAVA_THROWS = re.compile(r"[\s\w$.,]*")


def _java_decl(code: str, bound: int, name_pos: int, lang: str) -> Optional[Tuple[int, bool, bool]]:
    seg = code[bound:name_pos]
    annotated = bool(_JAVA_TEST_ANNOT.search(seg))
    seg = _JAVA_ANNOT.sub(lambda m: " " * len(m.group()), seg)
    if lang == "csharp":
        seg = _CS_ATTR.sub(lambda m: " " * len(m.group()), seg)
    off = _skip_ws(seg, 0)
    rest = _strip_angles(seg[off:])
    if not _JAVA_PREFIX_OK.match(rest):
        return None
    words = _WORD.findall(rest)
    statement = _JAVA_STATEMENT if lang == "java" else _CS_STATEMENT
    if any(w in statement for w in words):
        return None
    modifiers = _JAVA_MODIFIERS if lang == "java" else _CS_MODIFIERS
    return bound + off, any(w not in modifiers for w in words), annotated


def _java_after_params(code: str, rp: int, lang: str) -> Tuple[int, int]:
    """(body brace, -1), (-1, expression end) or (-1, -1) after a parameter list."""
    n = len(code)
    i = _skip_ws(code, rp + 1)
    if code.startswith("throws", i) and not _is_ident_char(code[i + 6:i + 7] or " "):
        i = _skip_ws(code, _JAVA_THROWS.match(code, i + 6).end())
    if lang == "csharp":
        m = re.compile(r":\s*(?:base|this)\s*\(").match(code, i)
        if m:
            close = _match(code, m.end() - 1)
            if close < 0:
                return -1, -1
            i = _skip_ws(code, close + 1)
        if code.startswith("where", i) and not _is_ident_char(code[i + 5:i + 6] or " "):
            k = i
            while k < min(n, i + 300) and code[k] != "{" and not code.startswith("=>", k) and code[k] != ";":
                k += 1
            i = k
        if code.startswith("=>", i):
            return -1, _expr_end(code, i + 2)
    if i < n and code[i] == "{":
        return i, -1
    return -1, -1


def _java_symbols(src: _Src) -> List[_Sym]:
    code = src.code or ""
    lang = src.lang
    n = len(code)
    pairs = _brace_pairs(code)
    scope: Dict[int, Tuple[str, Optional[str]]] = {}
    for m in _CS_NAMESPACE.finditer(code):
        scope[m.end() - 1] = ("ns", None)
    types = [m for m in _JAVA_TYPE.finditer(code)]
    out: List[_Sym] = []
    walk = _Scope(code)

    def container_of(stack: List[int]) -> Optional[str]:
        for b in reversed(stack):
            sk = scope.get(b)
            if sk and sk[0] == "class":
                return sk[1]
        return None

    def visit_type(m, stack: List[int]) -> None:
        kw, name = m.group(1), m.group(2)
        b = _find_body_brace(code, m.end(), 1500)
        if b < 0:
            return
        scope[b] = ("class", name)
        kind = {"class": "class", "record": "class", "interface": "interface", "@interface": "interface",
                "enum": "enum", "struct": "struct"}[kw]
        out.append(_mk(src, name, kind, _java_type_start(code, m.start()), m.start(2), b, b,
                       pairs.get(b, n - 1), container_of(stack)))

    def visit_method(m, stack: List[int]) -> Optional[Tuple[int, int]]:
        name = m.group(1)
        if name in _JAVA_NOT_METHOD or not stack:
            return None
        sk = scope.get(stack[-1])
        if not sk or sk[0] != "class":
            return None
        rp = _match(code, m.end() - 1)
        if rp < 0:
            return None
        body, expr_end = _java_after_params(code, rp, lang)
        if body < 0 and expr_end < 0:
            return None
        decl = _java_decl(code, _boundary(code, m.start(1)), m.start(1), lang)
        if decl is None:
            return None
        decl_start, has_type, annotated = decl
        cls = sk[1]
        if not has_type and name != cls:
            return None
        if body >= 0:
            end = pairs.get(body, n - 1)
            out.append(_mk(src, name, "method", decl_start, m.start(1), body, rp + 1, end, cls, annotated=annotated))
            return body, end
        out.append(_mk(src, name, "method", decl_start, m.start(1), rp + 1, rp + 1, expr_end, cls,
                       annotated=annotated))
        return None

    ti = 0
    pos = 0
    while True:
        m = _JAVA_CAND.search(code, pos)
        nxt = m.start(1) if m is not None else n + 1
        while ti < len(types) and types[ti].start() <= nxt:
            t = types[ti]
            ti += 1
            if t.start() > walk.skip_until:
                visit_type(t, walk.at(t.start()))
        if m is None:
            break
        start = m.start(1)
        if start <= walk.skip_until:
            pos = walk.skip_until + 1
            continue
        done = visit_method(m, walk.at(start))
        if done:
            walk.skip(*done)
            pos = done[1] + 1
        else:
            pos = m.end()
    return out


def _java_type_start(code: str, pos: int) -> int:
    """Start of a type declaration including its modifiers on the same line (annotations excluded)."""
    line_start = max(code.rfind("\n", max(0, pos - 160), pos) + 1, pos - 160)
    m = re.search(r"(?:(?:public|protected|private|internal|static|final|abstract|sealed|non-sealed|strictfp|"
                  r"partial|readonly|unsafe|new|file)\s+)+$", code[line_start:pos])
    return line_start + m.start() if m else pos


# ------------------------------------------------------------------------------------------- c / c++

_C_CLASS = re.compile(r"(?<![\w$])(class|struct|union|enum(?:[ \t]+(?:class|struct))?)\s+"
                      r"(?:(?:\[\[[^\]]*\]\]|alignas\s*\([^)]*\)|__attribute__\s*\(\([^)]*\)\)|__declspec\s*\([^)]*\))\s*)*"
                      r"([A-Za-z_]\w*)\s*(?:final\s*)?(?::(?!:)[^;{}]*)?\{")
_C_TYPEDEF_ANON = re.compile(r"(?<![\w$])typedef\s+(struct|union|enum)\s*\{")
_C_TYPEDEF_NAME = re.compile(r"\s*([A-Za-z_]\w*)\s*;")
_C_NAMESPACE = re.compile(r"(?<![\w$])(?:inline\s+)?namespace(?:\s+([A-Za-z_][\w:]*))?\s*\{")
_C_EXTERN = re.compile(r"(?<![\w$])extern\s*\"[^\"\n]*\"\s*\{")
# A match must start at an identifier or '~' (never inside whitespace): with a leading optional
# whitespace run, every offset of a long blanked comment would rescan it (quadratic time).
_C_FUNC = re.compile(r"(?<![\w$])((?:[A-Za-z_]\w*\s*::\s*)*(?:~\s*)?[A-Za-z_]\w*)\s*\(")
_C_OPERATOR = re.compile(r"(?<![\w$])((?:[A-Za-z_]\w*\s*::\s*)*operator\s*(?:\(\s*\)|\[\s*\]|==|!=|<=|>=|<<|>>|\+=|-=|"
                         r"\*=|/=|->|\+\+|--|&&|\|\||[-+*/%<>=!&|^~]))\s*\(")
_C_TEST_MACRO = re.compile(r"(?<![\w$])(TEST|TEST_F|TEST_P|TYPED_TEST|TYPED_TEST_P|BOOST_AUTO_TEST_CASE|"
                           r"BOOST_FIXTURE_TEST_CASE)\s*\(\s*([A-Za-z_]\w*)\s*(?:,\s*([A-Za-z_]\w*)\s*)?[,)]")
_C_TEST_CASE = re.compile(r"(?<![\w$])(?:TEST_CASE|SCENARIO|TEST_CASE_METHOD)\s*\(\s*(?:[A-Za-z_]\w*\s*,\s*)?\"")
_C_NOT_FUNC = frozenset("""if for while switch catch return sizeof alignof decltype typeid static_assert new delete
throw do else case goto using namespace template typename operator defined __attribute__ __declspec alignas
noexcept requires co_await co_return co_yield void int char bool float double long short unsigned signed auto
const volatile static inline virtual explicit struct class union enum typedef extern register asm __asm__
_Static_assert _Generic offsetof va_arg""".split())
_C_STATEMENT = frozenset("""return case goto else do throw new delete sizeof typedef using co_return co_yield
co_await if for while switch break continue""".split())
_C_SPECIFIERS = frozenset("""static inline virtual explicit constexpr consteval constinit extern friend __inline
__inline__ __forceinline __stdcall __cdecl __fastcall mutable register thread_local _Noreturn
__noreturn""".split())
_C_LEAD = re.compile(r"\s*(?:template\s*<|\[\[|__attribute__\s*\(\(|alignas\s*\(|__declspec\s*\()")
_C_ATTR = re.compile(r"\[\[.*?\]\]|__attribute__\s*\(\(.*?\)\)|__declspec\s*\([^)]*\)|alignas\s*\([^)]*\)|"
                     r"extern\s*\"[^\"]*\"", re.S)
_C_PREFIX_OK = re.compile(r"[\w\s*&:]*\Z")
_C_QUAL = re.compile(r"(?:const|volatile|noexcept|override|final|mutable|try)\b|&&|&|\[\[.*?\]\]|"
                     r"__attribute__\s*\(|throw\s*\(|noexcept\s*\(", re.S)
_C_INIT_NAME = re.compile(r"[A-Za-z_][\w:]*(?:\s*<[^;{}()]*>)?")


def _c_symbol_mask(code: str) -> str:
    """The code mask with preprocessor directives blanked; each becomes a ';' statement boundary."""
    out: List[str] = []
    continued = False
    for line in code.split("\n"):
        if continued or line.lstrip().startswith("#"):
            continued = line.rstrip().endswith("\\")
            out.append((";" + " " * (len(line) - 1)) if line else "")
        else:
            out.append(line)
    return "\n".join(out)


def _c_init_list(code: str, i: int, pairs: Dict[int, int]) -> int:
    """Body brace after a constructor initializer list that starts at `i`, or -1."""
    n = len(code)
    for _ in range(64):
        i = _skip_ws(code, i)
        m = _C_INIT_NAME.match(code, i)
        if not m:
            return -1
        j = _skip_ws(code, m.end())
        if j < n and code[j] == "(":
            k = _match(code, j)
        elif j < n and code[j] == "{":
            k = pairs.get(j, -1)
        else:
            return -1
        if k < 0:
            return -1
        j = _skip_ws(code, k + 1)
        if code.startswith("...", j):
            j = _skip_ws(code, j + 3)
        if j < n and code[j] == ",":
            i = j + 1
            continue
        return j if j < n and code[j] == "{" else -1
    return -1


def _c_after_params(code: str, rp: int, pairs: Dict[int, int]) -> int:
    """Body brace of a function definition whose parameter list closes at `rp`, or -1."""
    n = len(code)
    i = rp + 1
    for _ in range(16):
        i = _skip_ws(code, i)
        if i >= n:
            return -1
        ch = code[i]
        if ch == "{":
            return i
        if ch in ";=,)":
            return -1
        if code.startswith("->", i):
            j = i + 2
            depth = 0
            stop = min(n, i + 400)
            while j < stop:
                cj = code[j]
                if cj in "(<[":
                    depth += 1
                elif cj in ")>]":
                    depth -= 1
                elif cj == "{" and depth <= 0:
                    return j
                elif cj in ";=" and depth <= 0:
                    return -1
                j += 1
            return -1
        if ch == ":" and not code.startswith("::", i):
            return _c_init_list(code, i + 1, pairs)
        m = _C_QUAL.match(code, i)
        if not m:
            return -1
        j = m.end()
        if code[j - 1] == "(":
            k = _match(code, j - 1)
            if k < 0:
                return -1
            j = k + 1
        i = j
    return -1


def _c_decl(code: str, bound: int, name_pos: int) -> Optional[Tuple[int, bool]]:
    """(declaration start, has a return type) when the text before a name looks like a declaration."""
    seg = code[bound:name_pos]
    off = 0
    for _ in range(8):
        m = _C_LEAD.match(seg, off)
        if not m:
            break
        tok = m.group().strip()
        if tok.startswith("template"):
            close = _match_angle(seg, m.end() - 1)
        elif tok.startswith("[["):
            close = seg.find("]]", m.end())
            close = close + 1 if close >= 0 else -1
        else:
            close = _match(seg, m.end() - 1)
        if close < 0:
            return None
        off = close + 1
    off = _skip_ws(seg, off)
    rest = _strip_angles(_C_ATTR.sub(" ", seg[off:]))
    if not _C_PREFIX_OK.match(rest):
        return None
    words = _WORD.findall(rest)
    if any(w in _C_STATEMENT for w in words):
        return None
    return bound + off, any(w not in _C_SPECIFIERS for w in words)


class _Scope(object):
    """Enclosing open braces at increasing positions. Accepted function bodies are jumped over, so
    nothing inside them is scanned again (candidates there are not definitions)."""

    def __init__(self, code: str):
        self.code = code
        self.braces = [m.start() for m in _BRACES.finditer(code)]
        self.stack: List[int] = []
        self.bi = 0
        self.skip_open: Dict[int, int] = {}
        self.skip_until = -1

    def at(self, pos: int) -> List[int]:
        braces, code, stack = self.braces, self.code, self.stack
        bi = self.bi
        while bi < len(braces) and braces[bi] < pos:
            b = braces[bi]
            close = self.skip_open.get(b)
            if close is not None:
                bi = bisect.bisect_right(braces, close)
                continue
            if code[b] == "{":
                stack.append(b)
            elif stack:
                stack.pop()
            bi += 1
        self.bi = bi
        return stack

    def skip(self, body: int, close: int) -> None:
        self.skip_open[body] = close
        self.skip_until = max(self.skip_until, close)


def _prev_index(code: str, pos: int) -> int:
    k = pos - 1
    while k >= 0 and code[k].isspace():
        k -= 1
    return k


def _c_symbols(src: _Src) -> List[_Sym]:
    code = _c_symbol_mask(src.code or "")
    n = len(code)
    pairs = _brace_pairs(code)
    scope: Dict[int, Tuple[str, Optional[str]]] = {}
    for m in _C_NAMESPACE.finditer(code):
        scope[m.end() - 1] = ("ns", m.group(1))
        if m.group(1):
            src.namespaces.update(x for x in m.group(1).split("::") if x)
    for m in _C_EXTERN.finditer(code):
        scope[m.end() - 1] = ("ns", None)
    special: List[tuple] = []
    for m in _C_CLASS.finditer(code):
        special.append((m.start(), 0, "class", m))
    for m in _C_TYPEDEF_ANON.finditer(code):
        special.append((m.start(), 0, "typedef", m))
    for m in _C_TEST_MACRO.finditer(code):
        special.append((m.start(), 1, "testmacro", m))
    for m in _C_TEST_CASE.finditer(code):
        special.append((m.start(), 1, "testcase", m))
    special.sort(key=lambda c: (c[0], c[1]))
    out: List[_Sym] = []
    walk = _Scope(code)

    def container_of(stack: List[int]) -> Optional[str]:
        for b in reversed(stack):
            sk = scope.get(b)
            if sk and sk[0] == "class":
                return sk[1]
        return None

    def top_scope(stack: List[int]) -> Tuple[str, Optional[str]]:
        if not stack:
            return ("top", None)
        return scope.get(stack[-1], ("other", None))

    def visit_special(cand: tuple, stack: List[int]) -> Optional[Tuple[int, int]]:
        _pos, _order, typ, m = cand
        if typ == "class":
            b = m.end() - 1
            kw = m.group(1).split()[0]
            scope[b] = ("class", m.group(2))
            kind = {"class": "class", "struct": "struct", "union": "struct", "enum": "enum"}[kw]
            out.append(_mk(src, m.group(2), kind, m.start(), m.start(2), b, b, pairs.get(b, n - 1),
                           container_of(stack)))
            return None
        if typ == "typedef":
            b = m.end() - 1
            close = pairs.get(b, -1)
            tm = _C_TYPEDEF_NAME.match(code, close + 1) if close >= 0 else None
            if not tm:
                return None
            scope[b] = ("class", tm.group(1))
            kind = "enum" if m.group(1) == "enum" else "struct"
            out.append(_mk(src, tm.group(1), kind, m.start(), tm.start(1), b, b, tm.end() - 1, container_of(stack)))
            return None
        if top_scope(stack)[0] not in ("top", "ns"):
            return None
        lp = code.find("(", m.start())
        rp = _match(code, lp)
        if rp < 0:
            return None
        b = _skip_ws(code, rp + 1)
        if b >= n or code[b] != "{":
            return None
        if typ == "testmacro":
            name = m.group(3) or m.group(2)
            container = m.group(2) if m.group(3) else None
        else:
            q = m.end() - 1
            close = code.find('"', q + 1)
            name = _test_name(src.text[q + 1:close]) if close > q else ""
            container = None
        if not name:
            return None
        end = pairs.get(b, n - 1)
        out.append(_mk(src, name, "function", m.start(), -1, b, b, end, container, test_case=True))
        return b, end

    def visit_func(m, stack: List[int]) -> Optional[Tuple[int, int]]:
        pos = m.start(1)
        sk = top_scope(stack)
        if sk[0] not in ("top", "ns", "class"):
            return None
        qual = re.sub(r"\s+", "", m.group(1))
        parts = qual.split("::")
        name = parts[-1]
        bare = name.lstrip("~")
        if bare in _C_NOT_FUNC and not name.startswith("operator"):
            return None
        k = _prev_index(code, pos)
        if k >= 0 and (code[k] == "." or (code[k] == ">" and k > 0 and code[k - 1] == "-")):
            return None
        rp = _match(code, m.end() - 1)
        if rp < 0:
            return None
        body = _c_after_params(code, rp, pairs)
        if body < 0:
            return None
        decl = _c_decl(code, _boundary(code, pos), pos)
        if decl is None:
            return None
        decl_start, has_type = decl
        cls = sk[1] if sk[0] == "class" else None
        qualifier = parts[-2] if len(parts) > 1 else None
        if not has_type and not (name.startswith("~") or (qualifier and qualifier == bare) or (cls and cls == bare)):
            return None
        if qualifier:
            kind, container, qualified = "method", qualifier, True
        elif cls:
            kind, container, qualified = "method", cls, False
        else:
            kind, container, qualified = "function", None, False
        end = pairs.get(body, n - 1)
        out.append(_mk(src, name, kind, decl_start, pos, body, rp + 1, end, container, qualified=qualified))
        return body, end

    si = 0
    pos = 0
    operator: Optional["re.Match[str]"] = None
    operators_left = "operator" in code
    while True:
        m = _C_FUNC.search(code, pos)
        if operators_left:
            if operator is None or operator.start(1) < pos:
                operator = _C_OPERATOR.search(code, pos)
                operators_left = operator is not None
            if operator is not None and (m is None or operator.start(1) <= m.start(1)):
                m = operator
        nxt = m.start(1) if m is not None else n + 1
        while si < len(special) and special[si][0] <= nxt:
            cand = special[si]
            si += 1
            if cand[0] <= walk.skip_until:
                continue
            done = visit_special(cand, walk.at(cand[0]))
            if done:
                walk.skip(*done)
        if m is None:
            break
        start = m.start(1)
        if start <= walk.skip_until:
            pos = walk.skip_until + 1
            continue
        done = visit_func(m, walk.at(start))
        if done:
            walk.skip(*done)
            pos = done[1] + 1
        else:
            pos = m.end()
    return out


# ------------------------------------------------------------------- go, rust, kotlin, php, swift, shell

_KW_SPECS = {
    "go": (re.compile(r"(?m)^func[ \t]*(?:\((?P<recv>[^)]*)\)[ \t]*)?(?P<name>[A-Za-z_]\w*)[ \t]*(?:\[[^\]]*\][ \t]*)?\("),
           re.compile(r"(?m)^type[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*(?:\[[^\]]*\][ \t]*)?(?P<kw>struct|interface)\b")),
    "rust": (re.compile(r"(?<![\w$])fn[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*(?:<[^{;()]*>[ \t]*)?\("),
             re.compile(r"(?<![\w$])(?P<kw>struct|enum|trait|union|impl|mod)\b(?P<head>[^;{]*)\{")),
    "kotlin": (re.compile(r"(?<![\w$])fun[ \t]+(?:<[^>]*>[ \t]*)?(?:[\w.]+\.)?(?P<name>[A-Za-z_]\w*)[ \t]*\("),
               re.compile(r"(?<![\w$.])(?P<kw>class|interface|object)[ \t]+(?P<name>[A-Za-z_]\w*)")),
    "php": (re.compile(r"(?<![\w$])function[ \t]+&?[ \t]*(?P<name>[A-Za-z_]\w*)[ \t]*\("),
            re.compile(r"(?<![\w$])(?P<kw>class|interface|trait|enum)[ \t]+(?P<name>[A-Za-z_]\w*)")),
    "swift": (re.compile(r"(?<![\w$])func[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*(?:<[^>]*>[ \t]*)?\("),
              re.compile(r"(?<![\w$])(?P<kw>class|struct|enum|protocol|extension|actor)[ \t]+(?P<name>[A-Za-z_]\w*)")),
    "shell": (re.compile(r"(?m)^[ \t]*(?:function[ \t]+)?(?P<name>[A-Za-z_][\w.:-]*)[ \t]*\([ \t]*\)[ \t]*(?=\{)|"
                         r"^[ \t]*function[ \t]+(?P<name2>[A-Za-z_][\w.:-]*)[ \t]*(?=\{)"), None),
}
_KW_TYPE_KIND = {"struct": "struct", "interface": "interface", "enum": "enum", "trait": "interface",
                 "union": "struct", "class": "class", "object": "class", "protocol": "interface",
                 "actor": "class"}
_RUST_TEST_ATTR = re.compile(r"#\[\s*(?:[\w:]+::)?test\b")


def _kw_after_params(code: str, rp: int, lang: str) -> Tuple[int, int]:
    """(body brace, -1) or (-1, expression end) or (-1, -1) after a parameter list."""
    n = len(code)
    i = rp + 1
    depth = 0
    stop = min(n, i + 400)
    while i < stop:
        ch = code[i]
        if ch in "([<":
            depth += 1
        elif ch in ")]>":
            depth = max(0, depth - 1)
        elif depth == 0:
            if ch == "{":
                return i, -1
            if ch == ";":
                return -1, -1
            if ch == "=" and lang == "kotlin" and code[i + 1:i + 2] not in (">", "="):
                return -1, _expr_end(code, i + 1)
            if ch == "\n":
                if lang == "go":
                    return -1, -1
                if lang in ("kotlin", "swift"):
                    # a declaration without a body (interface, protocol) ends at the line break
                    nxt = _skip_ws(code, i + 1)
                    if nxt >= n or code[nxt] not in ("{=" if lang == "kotlin" else "{"):
                        return -1, -1
        i += 1
    return -1, -1


def _header_end(code: str, pos: int) -> int:
    """Last character of a declaration header without a body (primary constructor included)."""
    n = len(code)
    k = _skip_ws(code, pos)
    if k < n and code[k] == "<":
        close = _match_angle(code, k)
        k = _skip_ws(code, close + 1) if close >= 0 else k
    if k < n and code[k] == "(":
        close = _match(code, k)
        if close >= 0:
            k = close + 1
    newline = code.find("\n", k)
    end = (n if newline < 0 else newline) - 1
    while end > pos and code[end].isspace():
        end -= 1
    return max(end, pos - 1)


def _rust_type_name(kw: str, head: str) -> Optional[str]:
    text = _strip_angles(head)
    if kw == "impl":
        if re.search(r"\bfor\b", text):
            text = re.split(r"\bfor\b", text)[-1]
        text = re.split(r"\bwhere\b", text)[0]
    names = re.findall(r"[A-Za-z_]\w*", text.split("(")[0])
    names = [x for x in names if x not in ("pub", "crate", "dyn", "mut", "unsafe")]
    return names[-1] if kw == "impl" and names else (names[0] if names else None)


def _kw_symbols(src: _Src) -> List[_Sym]:
    lang = src.lang
    fn_re, type_re = _KW_SPECS[lang]
    code = src.code or ""
    n = len(code)
    pairs = _brace_pairs(code)
    scope: Dict[int, Tuple[str, Optional[str]]] = {}
    cands: List[tuple] = []
    if type_re is not None:
        for m in type_re.finditer(code):
            cands.append((m.start(), 0, "type", m))
    for m in fn_re.finditer(code):
        cands.append((m.start(), 1, "fn", m))
    cands.sort(key=lambda c: (c[0], c[1]))
    out: List[_Sym] = []

    def container_of(stack: List[int]) -> Optional[str]:
        for b in reversed(stack):
            sk = scope.get(b)
            if sk and sk[0] == "class":
                return sk[1]
        return None

    def visit(cand: tuple, stack: List[int]) -> None:
        _pos, _order, typ, m = cand
        if typ == "type":
            kw = m.group("kw")
            if lang == "rust":
                name = _rust_type_name(kw, m.group("head"))
                b = m.end() - 1
            else:
                name = m.group("name")
                b = _find_body_brace(code, m.end(), 800, line_bound=lang == "kotlin")
            if not name:
                return
            if b < 0:
                if lang == "kotlin" and kw == "class":   # a class without a body: `data class P(val x: Int)`
                    end = _header_end(code, m.end())
                    out.append(_mk(src, name, "class", m.start(), m.start("name"), end + 1, end, end,
                                   container_of(stack)))
                return
            scope[b] = ("class", name) if kw != "mod" else ("ns", name)
            if kw in ("impl", "extension", "mod"):
                return
            out.append(_mk(src, name, _KW_TYPE_KIND.get(kw, "class"), m.start(), m.start(), b, b,
                           pairs.get(b, n - 1), container_of(stack)))
            return
        if lang == "shell":
            name = m.group("name") or m.group("name2")
            b = m.end()
            if b >= n or code[b] != "{":
                return
            out.append(_mk(src, name, "function", _skip_ws(code, m.start()), m.start(), b, b, pairs.get(b, n - 1)))
            return
        name = m.group("name")
        rp = _match(code, m.end() - 1)
        if rp < 0:
            return
        body, expr_end = _kw_after_params(code, rp, lang)
        if body < 0 and expr_end < 0:
            return
        top = scope.get(stack[-1], ("other", None)) if stack else ("top", None)
        recv = m.groupdict().get("recv")
        if lang == "go" and recv:
            words = re.findall(r"[A-Za-z_]\w*", _strip_angles(recv.replace("[", "<").replace("]", ">")))
            kind, container = "method", (words[-1] if words else None)
        elif top[0] == "class":
            kind, container = "method", top[1]
        else:
            kind, container = "function", container_of(stack)
        if lang == "rust":
            annotated = bool(_RUST_TEST_ATTR.search(code, _boundary(code, m.start()), m.start()))
        elif lang == "kotlin":
            annotated = bool(_JAVA_TEST_ANNOT.search(code, _boundary(code, m.start()), m.start()))
        else:
            annotated = False
        decl = _skip_ws(code, m.start())
        if body >= 0:
            scope[body] = ("func", None)
            out.append(_mk(src, name, kind, decl, m.start("name"), body, rp + 1, pairs.get(body, n - 1), container,
                           annotated=annotated))
        else:
            out.append(_mk(src, name, kind, decl, m.start("name"), rp + 1, rp + 1, expr_end, container,
                           annotated=annotated))

    _sweep(code, cands, visit)
    return out


# --------------------------------------------------------------------------------------------- ruby

_RB_DEF = re.compile(
    r"(?m)^[ \t]*(?:(?:private|protected|public|module_function|private_class_method)[ \t]+)?"
    r"(?:(?P<kw>def)[ \t]+(?:self\.)?(?P<name>[A-Za-z_]\w*[?!=]?)"
    r"|(?P<tkw>class|module)[ \t]+(?P<tname>(?:[A-Z]\w*::)*[A-Z]\w*)"
    r"|(?P<sclass>class[ \t]*<<[ \t]*self(?!\w)))")
_RB_END = re.compile(r"^[ \t]*end(?![\w?!])")
_RB_CONTINUES = re.compile(r"^[ \t]*(?:rescue|ensure|else|elsif|when|in)(?![\w?!])")
_RB_ENDLESS = re.compile(r"^[ \t]*(?:\([^)\n]*\))?[ \t]*=(?!=|~)")
_RB_ONE_LINE = re.compile(r"(?:^|[;\s])end[ \t]*(?:#.*)?$")
_RB_TEST = re.compile(r"(?m)^[ \t]*(?:it|specify|test|scenario|example)[ \t]*\(?[ \t]*(['\"])"
                      r"((?:[^'\"\\\n]|\\.){1,200})\1")


def _rb_block_end(src: _Src, i: int, indent: int) -> int:
    """1-based last line of the block whose header is line index `i`: the `end` at the same indent."""
    lines, raw, n = src.code_lines(), src.lines, src.n
    last = i
    j = i + 1
    while j < n and j < len(lines):
        s = lines[j].strip()
        if s:
            ind = _indent(raw[j])
            if ind < indent:
                return last + 1
            if ind == indent:
                if _RB_END.match(lines[j]):
                    return j + 1
                if not _RB_CONTINUES.match(lines[j]):
                    return last + 1
            last = j
        j += 1
    return last + 1


def _ruby_symbols(src: _Src) -> List[_Sym]:
    """Ruby definitions (`def`, `class`, `module`), their bodies delimited by the `end` at the same
    indent, plus `it "..."` examples of test files (counted as test cases)."""
    code = src.code or ""
    lines = src.code_lines()
    n = min(src.n, len(lines))
    out: List[_Sym] = []
    stack: List[list] = []   # [indent, kind, name, end_line]

    def parent_container() -> Optional[str]:
        return next((s[2] for s in reversed(stack) if s[1] == "class" and s[2]), None)

    for m in _RB_DEF.finditer(code):
        i = src.line_of(m.start()) - 1
        if i >= n:
            continue
        indent = _indent(src.lines[i])
        line_start = src.starts[i]
        line_code = lines[i]
        while stack and (stack[-1][3] < i + 1 or stack[-1][0] >= indent):
            stack.pop()
        if m.group("sclass"):
            end_line = _rb_block_end(src, i, indent)
            stack.append([indent, "sclass", parent_container(), end_line])
            continue
        kw = m.group("kw") or m.group("tkw")
        name = m.group("name") or m.group("tname")
        name_pos = m.start("name") if m.group("name") else m.start("tname")
        if "::" in name:
            name = name.rsplit("::", 1)[-1]
        rest = line_code[m.end() - line_start:]
        if kw == "def" and _RB_ENDLESS.match(rest):
            end_line = i + 1
        elif _RB_ONE_LINE.search(line_code) and (kw != "def" or ";" in line_code or " end" in line_code):
            end_line = i + 1
        else:
            end_line = _rb_block_end(src, i, indent)
        if kw == "def":
            kind = "method" if stack else "function"
            container = parent_container()
        else:
            kind, container = "class", parent_container()
        decl = _skip_ws(code, line_start)
        sig_end = line_start + len(line_code)
        last = min(end_line, n) - 1
        body_start = min(sig_end + 1, len(code))
        body_end = src.starts[last] + len(lines[last]) if last < len(lines) else len(code)
        out.append(_Sym(name, kind, i + 1, end_line, _signature(src, decl, sig_end), container, name_pos,
                        body_start, body_end))
        stack.append([indent, "class" if kw != "def" else "func", name if kw != "def" else None, end_line])
    if src.is_test:
        text = src.text
        for m in _RB_TEST.finditer(text):
            if code[m.start():m.start(1)] != text[m.start():m.start(1)]:
                continue   # inside a comment or a string
            i = src.line_of(m.start()) - 1
            if i >= n:
                continue
            end_line = _rb_block_end(src, i, _indent(src.lines[i]))
            decl = _skip_ws(code, src.starts[i])
            out.append(_Sym(_test_name(m.group(2)), "function", i + 1, end_line, _signature(src, decl, m.end()),
                            None, -1, m.end(), src.starts[end_line - 1] + len(lines[end_line - 1]) if end_line - 1
                            < len(lines) else len(code), test_case=True))
    out.sort(key=lambda s: (s.start_line, -s.end_line, s.name))
    return out


# ------------------------------------------------------------------------------------ symbol assembly

_CALL = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*\(")
_RB_CALL = re.compile(r"\.([A-Za-z_]\w*[?!]?)")
_NAME_RUN = re.compile(r"[\w$~:]+")


_CONTAINER_KINDS = ("class", "struct", "interface", "enum")


def _assemble_symbols(srcs: List[_Src], found: Dict[str, List[_Sym]]) -> Tuple[List[Symbol], int]:
    """model.Symbol list with calls, plus the static test count.

    A function's calls are the repo symbol names written as `name(` in its body. Its own name counts
    only when another symbol has the same name (a wrapper calling the function it wraps), never for
    plain recursion. A class's calls are the union of its members' calls, so member declarations in
    a class body (C++ prototypes, interface methods) are not mistaken for calls.
    """
    names: Dict[str, int] = {}
    class_names: Set[str] = set()
    namespaces: Set[str] = set()
    for src in srcs:
        namespaces |= src.namespaces
    for syms in found.values():
        for s in syms:
            names[s.name] = names.get(s.name, 0) + 1
            if s.kind in _CONTAINER_KINDS:
                class_names.add(s.name)
    symbols: List[Symbol] = []
    tests = 0
    for src in srcs:
        syms = found.get(src.path)
        if not syms:
            continue
        code = src.code or ""
        # Definition names are blanked first, so `def inner(` or `void Foo::bar(` never counts as a call.
        spans = sorted({m.span() for m in (_NAME_RUN.match(code, s.name_pos) for s in syms if s.name_pos >= 0)
                        if m is not None})
        merged: List[Tuple[int, int]] = []
        for a, b in spans:
            if merged and a < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        call_code = _splice(code, _blank(code), merged) if merged else code
        unique: List[_Sym] = []
        seen: Set[tuple] = set()
        for s in sorted(syms, key=lambda x: (x.start_line, -x.end_line, x.name, x.kind)):
            key = (s.name, s.start_line, s.kind)
            if key not in seen:
                seen.add(key)
                unique.append(s)
        direct: List[Set[str]] = []
        for s in unique:
            if s.kind in _CONTAINER_KINDS or s.body_end < s.body_start:
                direct.append(set())
                continue
            calls = {x for x in _CALL.findall(call_code, s.body_start, s.body_end + 1) if x in names}
            if src.lang == "ruby":   # Ruby calls methods without parentheses: `store.save`
                calls |= {x for x in _RB_CALL.findall(call_code, s.body_start, s.body_end + 1) if x in names}
            if names.get(s.name, 0) <= 1:
                calls.discard(s.name)
            direct.append(calls)
        by_start = sorted(range(len(unique)), key=lambda j: unique[j].body_start)
        body_starts = [unique[j].body_start for j in by_start]
        for k, s in enumerate(unique):
            calls = direct[k]
            if s.kind in _CONTAINER_KINDS:
                calls = set()
                lo = bisect.bisect_left(body_starts, s.body_start)
                hi = bisect.bisect_right(body_starts, s.body_end)
                for j in by_start[lo:hi]:
                    member = unique[j]
                    if j != k and member.kind not in _CONTAINER_KINDS and member.body_end <= s.body_end:
                        calls |= direct[j]
                if names.get(s.name, 0) <= 1:
                    calls.discard(s.name)
            kind, container = s.kind, s.container
            if s.qualified and container in namespaces and container not in class_names:
                kind, container = "function", None
            start = min(max(1, s.start_line), max(1, src.n))
            end = min(max(start, s.end_line), max(1, src.n))
            lowered = s.name.lower()
            is_test = src.is_test or s.test_case or lowered.startswith("test")
            constructor = kind == "method" and s.name == container
            if kind in ("function", "method") and not constructor and \
                    (s.test_case or s.annotated or (src.is_test and lowered.startswith("test"))):
                tests += 1
            symbols.append(Symbol(name=s.name, kind=kind, path=src.path, start_line=start, end_line=end,
                                  signature=s.sig, container=container, is_test=is_test, calls=sorted(calls)))
    symbols.sort(key=lambda x: (x.path, x.start_line, -x.end_line, x.name, x.kind))
    return symbols, tests


# ======================================================================================== constants

_PY_CONST = re.compile(r"^[ \t]*([A-Z][A-Z0-9_]*)[ \t]*(?::[^=\n]+)?=(?!=)[ \t]*(\S.*)$")
_JS_CONST = re.compile(r"^[ \t]*(?:export[ \t]+)?(?:const[ \t]+|static[ \t]+(?:readonly[ \t]+)?)([A-Z][A-Z0-9_]*)"
                       r"[ \t]*(?::[^=\n]+)?=(?![=>])[ \t]*(\S.*)$")
_JAVA_CONST = re.compile(r"^[ \t]*((?:(?:public|protected|private|internal|static|final|readonly|const|new)[ \t]+)+)"
                         r"([\w$.<>\[\]?, ]+?)[ \t]+([A-Za-z_$][\w$]*)[ \t]*=[ \t]*([^;]+);")
_C_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)[ \t]+(\S.*)$")
_C_CONST = re.compile(r"^[ \t]*(?P<lhs>[A-Za-z_][\w:<>,*& \t]*?)\b(?P<name>[A-Za-z_]\w*)[ \t]*(?:\[[^\]\n]*\])?"
                      r"[ \t]*=[ \t]*(?P<val>[^;\n]+);")
_GO_CONST = re.compile(r"^[ \t]*(?:const[ \t]+)?([A-Za-z_]\w*)(?:[ \t]+[\w.\[\]*]+)?[ \t]*=[ \t]*(\S.*)$")
_RUST_CONST = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:const|static)[ \t]+([A-Z][A-Z0-9_]*)[ \t]*:[^=\n]+"
                         r"=[ \t]*([^;\n]+);")
_KT_CONST = re.compile(r"^[ \t]*(?:(?:private|public|internal|protected)[ \t]+)?const[ \t]+val[ \t]+([A-Za-z_]\w*)"
                       r"[ \t]*(?::[^=\n]+)?=[ \t]*(\S.*)$")
_PHP_CONST = re.compile(r"^[ \t]*(?:(?:public|private|protected|final)[ \t]+)*const[ \t]+([A-Za-z_]\w*)[ \t]*=[ \t]*"
                        r"([^;\n]+);")

_NUM = (r"(?:0[xX][0-9a-fA-F][0-9a-fA-F_']*|0[bB][01][01_']*|0[oO][0-7][0-7_]*|"
        r"(?:\d[\d_']*(?:\.\d[\d_']*)?|\.\d[\d_']*)(?:[eE][-+]?\d+)?\.?)[uUlLfFdDmMnj]{0,3}")
_STR = (r"(?:[rRbBuU]{0,2}|u8|L)(?:\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|`[^`$\\\n]*`)")
_ARITH_RE = re.compile(r"(?:\s*(?:" + _NUM + r"|\*\*|//|<<|>>|[-+*/%|&^~()]))+\s*\Z")
_STR_RE = re.compile(_STR + r"\Z")
_C_CAST = re.compile(r"\(\s*(?:(?:unsigned|signed|const|long|short|struct)\s+)*[A-Za-z_][\w:]*\s*\**\s*\)"
                     r"(?=\s*[-+(\d.'\"~])")


def _split_top(text: str) -> List[str]:
    """Split on commas outside brackets and quotes."""
    parts: List[str] = []
    depth = 0
    quote = ""
    start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _encloses(text: str) -> bool:
    """The first character is a bracket closed by the last character."""
    closer = {"(": ")", "[": "]", "{": "}"}.get(text[:1])
    if not closer or text[-1:] != closer:
        return False
    depth = 0
    for i, ch in enumerate(text):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0 and i != len(text) - 1:
                return False
    return depth == 0


def _scalar_literal(value: str) -> bool:
    if _STR_RE.match(value):
        return True
    if value in ("True", "False", "true", "false"):
        return True
    return bool(_ARITH_RE.match(value)) and any(c.isdigit() for c in value) and \
        value.count("(") == value.count(")")


def _is_literal(value: str, lang: str, nested: bool = False) -> bool:
    """A literal as written: number, string, boolean, arithmetic of numbers, or a tuple/list of those."""
    v = value.strip()
    if not v or len(v) > 60:
        return False
    if lang in ("c", "cpp"):
        v = _C_CAST.sub("", v).strip()
        if not v:
            return False
    if not nested:
        wrapped = _encloses(v)
        inner = v[1:-1] if wrapped else v
        parts = _split_top(inner)
        is_tuple = len(parts) > 1 or (wrapped and v[0] in "[{")
        if is_tuple:
            if not wrapped and lang != "python":
                return False
            items = [p for p in parts if p.strip()]
            return bool(items) and all(_is_literal(p, lang, nested=True) for p in items)
    return _scalar_literal(v)


_CONST_HINTS = {
    "javascript": ("const", "static"), "typescript": ("const", "static"), "java": ("final",),
    "csharp": ("const", "readonly"), "c": ("const", "#"), "cpp": ("const", "#"), "go": ("const", ")"),
    "rust": ("const", "static"), "kotlin": ("const",), "php": ("const",), "swift": ("let",),
}
_RB_CONST = re.compile(r"^[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=(?![=~])[ \t]*(\S.*)$")
_SWIFT_CONST = re.compile(r"^[ \t]*((?:(?:public|private|internal|fileprivate|open|static|final|nonisolated|package)"
                          r"[ \t]+)*)let[ \t]+([A-Za-z_]\w*)[ \t]*(?::[^=\n]+)?=(?!=)[ \t]*(\S.*)$")


def _code_end(code_line: str) -> int:
    return len(code_line.rstrip())


def _file_constants(src: _Src) -> List[Tuple[str, str, int]]:
    """(name, value, line) of module- or class-level constants (function bodies are filtered later)."""
    lang = src.lang
    lines = src.code_lines()
    out: List[Tuple[str, str, int]] = []
    in_go_block = False
    keywords = _CONST_HINTS.get(lang, ())
    for i in range(min(src.n, len(lines))):
        cl = lines[i]
        # A constant definition is short and carries a hint word ("const", "final", ...; nothing for
        # Python, whose names are checked below); other lines never reach the backtracking regexes.
        if len(cl) > 400 or (keywords and not any(k in cl for k in keywords) and not in_go_block):
            continue
        raw = _nocr(src.lines[i])
        if lang == "python":
            head = cl.lstrip()[:1]
            if not ("A" <= head <= "Z") or _open(src.opens, i) or _open(src.opens, i + 1):
                continue
            m = _PY_CONST.match(cl)
            if not m or len(m.group(1)) < 2 or ";" in cl[m.start(2):]:
                continue
            value = raw[m.start(2):_code_end(cl)].strip()
            if _is_literal(value, lang):
                out.append((m.group(1), value, i + 1))
        elif lang in ("javascript", "typescript"):
            m = _JS_CONST.match(cl)
            if not m or len(m.group(1)) < 2:
                continue
            value = raw[m.start(2):_code_end(cl)].strip()
            if value.endswith(";"):
                value = value[:-1].strip()
            if _is_literal(value, lang):
                out.append((m.group(1), value, i + 1))
        elif lang in ("java", "csharp"):
            m = _JAVA_CONST.match(cl)
            if not m:
                continue
            mods = set(m.group(1).split())
            if lang == "java" and not {"static", "final"} <= mods:
                continue
            if lang == "csharp" and "const" not in mods and not {"static", "readonly"} <= mods:
                continue
            if m.group(3) == "serialVersionUID":
                continue
            value = raw[m.start(4):m.end(4)].strip()
            if _is_literal(value, lang):
                out.append((m.group(3), value, i + 1))
        elif lang in ("c", "cpp"):
            m = _C_DEFINE.match(cl)
            if m:
                if cl.rstrip().endswith("\\"):
                    continue
                value = raw[m.start(2):_code_end(cl)].strip()
                if _is_literal(value, lang):
                    out.append((m.group(1), value, i + 1))
                continue
            m = _C_CONST.match(cl)
            if m and re.search(r"\b(?:const|constexpr)\b", m.group("lhs")):
                value = raw[m.start("val"):m.end("val")].strip()
                if _is_literal(value, lang):
                    out.append((m.group("name"), value, i + 1))
        elif lang == "go":
            stripped = cl.strip()
            if re.match(r"^const\s*\($", stripped):
                in_go_block = True
                continue
            if in_go_block and stripped.startswith(")"):
                in_go_block = False
                continue
            if not in_go_block and not stripped.startswith("const "):
                continue
            m = _GO_CONST.match(cl)
            if m:
                value = raw[m.start(2):_code_end(cl)].strip()
                if _is_literal(value, lang):
                    out.append((m.group(1), value, i + 1))
        elif lang in ("rust", "kotlin", "php"):
            rx = {"rust": _RUST_CONST, "kotlin": _KT_CONST, "php": _PHP_CONST}[lang]
            m = rx.match(cl)
            if m:
                value = raw[m.start(2):m.end(2) if lang != "kotlin" else _code_end(cl)].strip()
                if _is_literal(value, lang):
                    out.append((m.group(1), value, i + 1))
        elif lang == "ruby":
            head = cl.lstrip()[:1]
            if not ("A" <= head <= "Z"):
                continue
            m = _RB_CONST.match(cl)
            if not m or len(m.group(1)) < 2:
                continue
            value = raw[m.start(2):_code_end(cl)].strip()
            if value.endswith(".freeze"):
                value = value[:-7].strip()
            if _is_literal(value, lang):
                out.append((m.group(1), value, i + 1))
        elif lang == "swift":
            m = _SWIFT_CONST.match(cl)
            if not m or ("static" not in m.group(1).split() and _indent(raw) > 0):
                continue   # a top-level `let` or a `static let`; a stored property with a default is not a constant
            value = raw[m.start(3):_code_end(cl)].strip()
            if _is_literal(value, lang):
                out.append((m.group(2), value, i + 1))
    return out


def _line_owner(syms: List[Symbol], n: int) -> List[int]:
    """Index (into syms) of the innermost symbol covering each 1-based line, or -1."""
    owner = [-1] * (n + 2)
    order = sorted(range(len(syms)), key=lambda k: (-(syms[k].end_line - syms[k].start_line), syms[k].start_line))
    for k in order:
        s = syms[k]
        for line in range(max(1, s.start_line), min(s.end_line, n) + 1):
            owner[line] = k
    return owner


def _constant_candidates(src: _Src, syms: List[_Sym]) -> List[Tuple[str, str, str, int]]:
    """(name, value, path, line) of the module- and class-level constants of one code file."""
    if src.kind != "code" or src.code is None:
        return []
    ranges = [(s.start_line, s.end_line) for s in syms if s.kind in ("function", "method")]
    return [(name, value, src.path, line) for name, value, line in _file_constants(src)
            if not any(a <= line <= b for a, b in ranges)]


def _constants(srcs: List[_Src], symbols: List[Symbol], found: List[Tuple[str, str, str, int]]) -> List[Constant]:
    """Constants with `used_in`: the innermost symbols whose body names them (code masks only)."""
    if not found:
        return []
    by_path: Dict[str, List[Symbol]] = {}
    for s in symbols:
        by_path.setdefault(s.path, []).append(s)
    names = {f[0] for f in found}
    definitions = {(f[2], f[3]) for f in found}
    uses: Dict[str, Set[str]] = {}
    for src in srcs:
        syms = by_path.get(src.path)
        if not syms or src.code is None:
            continue
        present = names.intersection(_WORD.findall(src.code))
        if not present:
            continue
        if len(present) > 40:   # many names: one pass over the identifiers beats a long alternation
            hits = ((m.start(), m.group()) for m in _WORD.finditer(src.code) if m.group() in present)
        else:
            alternation = "|".join(re.escape(x) for x in sorted(present, key=lambda x: (-len(x), x)))
            pattern = re.compile(r"(?<![\w$])(?:" + alternation + r")(?![\w$])")
            hits = ((m.start(), m.group()) for m in pattern.finditer(src.code))
        owner = _line_owner(syms, src.n)
        for pos, name in hits:
            line = src.line_of(pos)
            if (src.path, line) in definitions:
                continue
            k = owner[line] if line < len(owner) else -1
            if k >= 0:
                uses.setdefault(name, set()).add(syms[k].name)
    out = [Constant(name=name, value=value, path=path, line=line, used_in=sorted(uses.get(name, set())))
           for name, value, path, line in found]
    out.sort(key=lambda c: (c.path, c.line, c.name))
    return out


# =========================================================================================== readme

_README = re.compile(r"^readme(\.[A-Za-z0-9]+)?$", re.I)
_README_PREF = {".md": 0, ".markdown": 1, ".rst": 2, ".txt": 3, "": 4}
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_ATX = re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t]|$)")
_UNDERLINE = re.compile(r"^[ \t]{0,3}([=\-~^*#+\"'`:._])\1{2,}[ \t]*$")
_HR = re.compile(r"^[ \t]{0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)")
_TABLE_SEP = re.compile(r"^\|?[ \t]*:?-{2,}:?[ \t]*(?:\|[ \t]*:?-{2,}:?[ \t]*)+\|?$")
_MD_LINKISH = re.compile(r"!?\[[^\]]*\]\([^)]*\)|!?\[[^\]]*\]\[[^\]]*\]|<[^>\n]+>|https?://\S+")
_CHECKBOX = re.compile(r"^[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+\[ \][ \t]+\S")
_TODO_MARK = re.compile(r"\b(?:TODO|FIXME|XXX|HACK)\b")


def _find_readme(files: List[FileInfo]) -> Optional[str]:
    cands = []
    for f in files:
        if "/" in f.path or f.binary:
            continue
        m = _README.match(f.path)
        if m:
            cands.append((_README_PREF.get((m.group(1) or "").lower(), 5), f.path))
    return min(cands)[1] if cands else None


def _md_kind(line: str) -> str:
    s = line.strip()
    if not s:
        return "blank"
    if _FENCE.match(line):
        return "fence"
    if _ATX.match(line):
        return "heading"
    if _UNDERLINE.match(line):
        return "underline"
    if _HR.match(line):
        return "hr"
    if line.startswith(("    ", "\t")):
        return "code"
    if s.startswith(">"):
        return "quote"
    if s.startswith("|") or _TABLE_SEP.match(s):
        return "table"
    if s.startswith("<"):
        return "html"
    if _LIST_ITEM.match(line):
        return "list"
    if s.startswith(".. "):
        return "nonprose"
    if not re.search(r"[A-Za-z]{2}", _MD_LINKISH.sub("", s)):
        return "nonprose"
    return "prose"


def _fence_closes(line: str, fence: str) -> bool:
    m = _FENCE.match(line)
    return bool(m) and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and \
        not line.strip()[len(m.group(1)):].strip()


def _readme_summary(src: _Src, blocks: List[Tuple[int, int]]) -> Optional[TextSpan]:
    for allow_quote in (False, True):
        span = _first_paragraph(src, blocks, allow_quote)
        if span is not None:
            return span
    return None


def _first_paragraph(src: _Src, blocks: List[Tuple[int, int]], allow_quote: bool) -> Optional[TextSpan]:
    lines = [_nocr(x) for x in src.lines]
    n = len(lines)
    i = 0
    fence: Optional[str] = None
    stops = ("blank", "fence", "heading", "hr", "list", "quote", "table")
    while i < n:
        line = lines[i]
        if fence is not None:
            if _fence_closes(line, fence):
                fence = None
            i += 1
            continue
        kind = _md_kind(line)
        if kind == "fence":
            fence = _FENCE.match(line).group(1)
            i += 1
            continue
        quote = allow_quote and kind == "quote"
        if kind != "prose" and not quote:
            i += 1
            continue
        j = i
        heading = False
        while j + 1 < n:
            nk = _md_kind(lines[j + 1])
            if nk == "underline" and not quote:
                heading = True
                break
            if (nk != "quote") if quote else (nk in stops):
                break
            j += 1
        if heading:
            i = j + 2
            continue
        start, end = i + 1, j + 1
        text = "\n".join(lines[i:j + 1])
        if _overlaps(start, end, blocks) or len(re.findall(r"[A-Za-z]{2,}", text)) < 3:
            i = j + 1
            continue
        return TextSpan(path=src.path, start_line=start, end_line=end, text=text)
    return None


def _readme_headings(src: _Src, blocks: List[Tuple[int, int]]) -> List[TextSpan]:
    lines = [_nocr(x) for x in src.lines]
    found: List[int] = []
    fence: Optional[str] = None
    kinds: List[str] = []
    for i, line in enumerate(lines):
        if fence is not None:
            kinds.append("fenced")
            if _fence_closes(line, fence):
                fence = None
            continue
        kind = _md_kind(line)
        kinds.append(kind)
        if kind == "fence":
            fence = _FENCE.match(line).group(1)
        elif kind == "heading" and line.strip().strip("#").strip():
            found.append(i)
        elif kind == "underline" and i > 0 and kinds[i - 1] == "prose" and (i == 1 or kinds[i - 2] == "blank"):
            found.append(i - 1)
    out = []
    for i in sorted(set(found)):
        if not _in_blocks(i + 1, blocks):
            out.append(TextSpan(path=src.path, start_line=i + 1, end_line=i + 1, text=lines[i]))
    return out


def _todo_lines(src: _Src) -> List[int]:
    """Lines of unchecked Markdown check-list items, or of TODO/FIXME/XXX/HACK markers in comments."""
    found: List[int] = []
    if src.lang == "markdown":
        fence: Optional[str] = None
        for i, raw in enumerate(src.lines):
            line = _nocr(raw)
            if fence is not None:
                if _fence_closes(line, fence):
                    fence = None
                continue
            fm = _FENCE.match(line)
            if fm:
                fence = fm.group(1)
                continue
            if _CHECKBOX.match(line):
                found.append(i + 1)
    elif src.comm is not None and src.kind in ("code", "test", "config"):
        found = sorted({src.line_of(m.start()) for m in _TODO_MARK.finditer(src.comm)})
    return found


def _todo_items(srcs: List[_Src], lines: Dict[str, List[int]],
                blocks: Dict[str, List[Tuple[int, int]]]) -> List[TextSpan]:
    out: List[TextSpan] = []
    for src in srcs:
        file_blocks = blocks.get(src.path, [])
        for line in lines.get(src.path, ()):
            if 1 <= line <= src.n and not _in_blocks(line, file_blocks):
                out.append(TextSpan(path=src.path, start_line=line, end_line=line, text=src.span_text(line, line)))
    out.sort(key=lambda t: (t.path, t.start_line))
    return out


# ===================================================================================== dependencies

_SOURCE_RANK = {"manifest": 0, "import": 1, "include": 2}


class _Deps(object):
    """Collects dependency sites; one Dependency per name."""

    def __init__(self):
        self.items: Dict[str, list] = {}   # name -> [source, stdlib, set of (path, line)]
        self.scripts: List[Tuple[str, str]] = []    # (manifest path, "module:attr") console scripts
        self.js_entries: List[str] = []             # entry files named by package.json
        self.go_module: Optional[str] = None
        self.local_names: Set[str] = set()          # crate, gem, target and namespace names of the repo itself

    def add(self, name: str, source: str, stdlib: bool, path: str, line: int) -> None:
        name = (name or "").strip()
        if not name or line < 1:
            return
        item = self.items.get(name)
        if item is None:
            self.items[name] = [source, stdlib and source != "manifest", {(path, line)}]
            return
        if _SOURCE_RANK[source] < _SOURCE_RANK[item[0]]:
            item[0] = source
        item[1] = item[1] and stdlib and source != "manifest"
        item[2].add((path, line))

    def result(self) -> List[Dependency]:
        """One Dependency per name; the repository's own crates, gems, targets and namespaces (a
        second gemspec depending on the main gem, a workspace member depending on a sibling) are
        not dependencies."""
        local = self.local_names | {n.replace("-", "_") for n in self.local_names}
        return [Dependency(name=name, source=v[0], stdlib=v[1], sites=sorted(v[2])[:5])
                for name, v in sorted(self.items.items())
                if name not in local and name.replace("-", "_") not in local]


def _py_norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def _pep508_name(text: str) -> Optional[str]:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", text)
    return _py_norm(m.group(1)) if m else None


def _find_line(lines: List[str], pattern: "re.Pattern[str]", start: int = 0) -> int:
    for i in range(max(0, start), len(lines)):
        if pattern.search(lines[i]):
            return i + 1
    return 0


_TOML_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?$")
_TOML_KEY = re.compile(r"^\s*([A-Za-z0-9_.\-\"']+)\s*=\s*(.*)$")


def _toml_strings(lines: List[str], i: int, rest: str) -> List[Tuple[str, int]]:
    """Strings of a TOML array whose text starts in `rest` (after '=' on line index i)."""
    out: List[Tuple[str, int]] = []
    depth = 0
    started = False
    j = i
    text = rest
    while True:
        k = 0
        while k < len(text):
            ch = text[k]
            if ch == "#":
                break
            if ch in "\"'":
                e = k + 1
                while e < len(text) and text[e] != ch:
                    e += 2 if text[e] == "\\" and ch == '"' else 1
                if depth >= 1:
                    out.append((text[k + 1:e], j + 1))
                k = e + 1
                continue
            if ch == "[":
                depth += 1
                started = True
            elif ch == "]":
                depth -= 1
                if started and depth <= 0:
                    return out
            k += 1
        if not started:
            return out
        j += 1
        if j >= len(lines) or j > i + 500:
            return out
        text = lines[j]


def _toml_sections(lines: List[str]) -> Iterable[Tuple[str, str, str, int]]:
    """(section, key, rest of the line after '=', line index) for each key line."""
    section = ""
    for i, line in enumerate(lines):
        h = _TOML_HEADER.match(line)
        if h:
            section = re.sub(r"[\"'\s]", "", h.group(1))
            continue
        kv = _TOML_KEY.match(line)
        if kv:
            yield section, kv.group(1).strip("\"'"), kv.group(2), i


def _parse_manifest(src: _Src, deps: _Deps) -> None:
    lower = src.path.rsplit("/", 1)[-1].lower()
    lines = [_nocr(x) for x in src.lines]
    path = src.path
    if lower == "package.json" or lower == "composer.json":
        try:
            data = json.loads(src.text)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        sections = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies") \
            if lower == "package.json" else ("require", "require-dev")
        if lower == "composer.json":
            for section in ("autoload", "autoload-dev"):
                block = data.get(section)
                if isinstance(block, dict):
                    for mapping in block.values():
                        if isinstance(mapping, dict):
                            deps.local_names.update(k.strip("\\").split("\\")[0] for k in mapping if isinstance(k, str))
        for section in sections:
            block = data.get(section)
            if not isinstance(block, dict):
                continue
            sec_line = _find_line(lines, re.compile(r'"%s"\s*:' % re.escape(section)))
            for name in sorted(block):
                if lower == "composer.json" and (name == "php" or name.startswith("ext-")):
                    continue
                line = _find_line(lines, re.compile(r'^\s*"%s"\s*:' % re.escape(name)), max(0, sec_line - 1))
                deps.add(name, "manifest", False, path, line or sec_line or 1)
        if lower == "package.json":
            base = posixpath.dirname(path)
            targets: List[str] = []
            if isinstance(data.get("main"), str):
                targets.append(data["main"])
            bins = data.get("bin")
            if isinstance(bins, str):
                targets.append(bins)
            elif isinstance(bins, dict):
                targets.extend(v for _k, v in sorted(bins.items()) if isinstance(v, str))
            scripts = data.get("scripts")
            if isinstance(scripts, dict) and isinstance(scripts.get("start"), str):
                targets.extend(t for t in scripts["start"].split()
                               if not t.startswith("-") and re.search(r"\.[cm]?[jt]sx?$|/", t))
            for target in targets:
                joined = posixpath.normpath(posixpath.join(base, target))
                if not joined.startswith(".."):
                    deps.js_entries.append(joined)
        return
    if lower == "cmakelists.txt":
        for m in re.finditer(r"(?im)^[ \t]*(?:find_package|FetchContent_Declare)\s*\(\s*([A-Za-z0-9_.+-]+)", src.text):
            deps.add(m.group(1), "manifest", False, path, src.line_of(m.start(1)))
        return
    if _REQUIREMENTS.match(lower) or lower.endswith(".txt"):
        for i, line in enumerate(lines):
            s = line.strip()
            if not s or s.startswith(("#", "-")) or "://" in s.split("@")[0]:
                continue
            name = _pep508_name(s)
            if name:
                deps.add(name, "manifest", False, path, i + 1)
        return
    if lower == "pyproject.toml":
        for section, key, rest, i in _toml_sections(lines):
            if (section == "project" and key == "dependencies") or section == "project.optional-dependencies":
                for text, line in _toml_strings(lines, i, rest):
                    name = _pep508_name(text)
                    if name:
                        deps.add(name, "manifest", False, path, line)
            elif section in ("tool.poetry.dependencies", "tool.poetry.dev-dependencies") or \
                    (section.startswith("tool.poetry.group.") and section.endswith(".dependencies")):
                if key.lower() != "python":
                    deps.add(_py_norm(key), "manifest", False, path, i + 1)
            elif section in ("project.scripts", "project.gui-scripts", "tool.poetry.scripts"):
                target = rest.split("#")[0].strip().strip("\"'")
                if ":" in target:
                    deps.scripts.append((path, target))
        return
    if lower == "pipfile":
        for section, key, _rest, i in _toml_sections(lines):
            if section in ("packages", "dev-packages"):
                deps.add(_py_norm(key), "manifest", False, path, i + 1)
        return
    if lower == "cargo.toml":
        for i, line in enumerate(lines):
            h = re.match(r"^\s*\[\s*(?:workspace\.|target\.[^\]]*\.)?(?:dev-|build-)?dependencies\.([A-Za-z0-9_-]+)\s*\]",
                         line)
            if h:
                deps.add(h.group(1), "manifest", False, path, i + 1)
        for section, key, rest, i in _toml_sections(lines):
            if re.match(r"^(?:workspace\.|target\..*\.)?(?:dev-|build-)?dependencies$", section):
                deps.add(key, "manifest", False, path, i + 1)
            elif section in ("package", "lib", "workspace.package") and key == "name":
                crate = rest.split("#")[0].strip().strip("\"'")
                if crate:
                    deps.local_names.add(crate.replace("-", "_"))
        return
    if lower == "package.swift":
        for m in re.finditer(r"\.package\s*\(\s*(?:name\s*:\s*\"([^\"]+)\"\s*,\s*)?url\s*:\s*\"([^\"]+)\"", src.text):
            name = m.group(1) or m.group(2).rstrip("/").rsplit("/", 1)[-1]
            if name.endswith(".git"):
                name = name[:-4]
            deps.add(name, "manifest", False, path, src.line_of(m.start()))
        for m in re.finditer(r"\.(?:target|executableTarget|testTarget|macro|plugin|systemLibrary)\s*\(\s*name\s*:\s*"
                             r"\"([^\"]+)\"", src.text):
            deps.local_names.add(m.group(1))
        for m in re.finditer(r"^\s*name\s*:\s*\"([^\"]+)\"", src.text, re.M):
            deps.local_names.add(m.group(1))
        return
    if lower.endswith((".gemspec", ".podspec")):
        for i, line in enumerate(lines):
            m = re.search(r"""\.(?:add_(?:runtime_|development_)?dependency|dependency)\s*\(?\s*['"]([^'"]+)['"]""", line)
            if m:
                deps.add(m.group(1), "manifest", False, path, i + 1)
            nm = re.search(r"""\.name\s*=\s*['"]([^'"]+)['"]""", line)
            if nm:
                deps.local_names.add(nm.group(1))
        return
    if lower == "libs.versions.toml":
        for section, _key, rest, i in _toml_sections(lines):
            if section != "libraries":
                continue
            m = re.search(r"""module\s*=\s*["'][^"':]+:([^"']+)["']""", rest) or \
                re.search(r"""\bname\s*=\s*["']([^"']+)["']""", rest)
            if m:
                deps.add(m.group(1), "manifest", False, path, i + 1)
        return
    if lower in ("environment.yml", "environment.yaml"):
        in_deps = False
        for i, line in enumerate(lines):
            s = line.rstrip()
            if re.match(r"^dependencies\s*:", s):
                in_deps = True
                continue
            if not in_deps:
                continue
            if s and not s.startswith((" ", "\t", "-")):
                in_deps = False
                continue
            m = re.match(r"^\s*-\s*([A-Za-z0-9][A-Za-z0-9._-]*)", s)
            if m and m.group(1).lower() not in ("pip", "python"):
                deps.add(_py_norm(m.group(1)), "manifest", False, path, i + 1)
        return
    if lower == "setup.py":
        _parse_setup_py(src, deps)
        return
    if lower == "setup.cfg":
        section, key = "", ""
        for i, line in enumerate(lines):
            h = re.match(r"^\[(.+)\]\s*$", line)
            if h:
                section, key = h.group(1).strip(), ""
                continue
            kv = re.match(r"^([A-Za-z0-9_.-]+)\s*=\s*(.*)$", line)
            if kv:
                key, value = kv.group(1).strip(), kv.group(2).strip()
            elif key and line[:1] in (" ", "\t") and line.strip():
                value = line.strip()
            else:
                if line.strip() and not line.startswith((" ", "\t")):
                    key = ""
                continue
            if not value or value.startswith("#"):
                continue
            if section == "options" and key == "install_requires":
                name = _pep508_name(value)
                if name:
                    deps.add(name, "manifest", False, path, i + 1)
            elif section == "options.entry_points" and key == "console_scripts":
                em = re.match(r"^[\w.-]+\s*=\s*([\w.]+:[\w.]+)", value)
                if em:
                    deps.scripts.append((path, em.group(1)))
        return
    if lower == "pom.xml":
        in_dep = False
        for i, line in enumerate(lines):
            if "<dependency>" in line:
                in_dep = True
            m = re.search(r"<artifactId>\s*([^<\s]+)\s*</artifactId>", line)
            if m and in_dep:
                deps.add(m.group(1), "manifest", False, path, i + 1)
            if "</dependency>" in line:
                in_dep = False
        return
    if lower in ("build.gradle", "build.gradle.kts"):
        rx = re.compile(r"""^\s*(?:implementation|api|compile|compileOnly|runtimeOnly|testImplementation|testCompile|"""
                        r"""testRuntimeOnly|testCompileOnly|androidTestImplementation|kapt|ksp|annotationProcessor|"""
                        r"""developmentOnly)\s*\(?\s*(?:platform\s*\(\s*)?["']([^:"'\s]+):([^:"'\s]+)""")
        for i, line in enumerate(lines):
            m = rx.match(line)
            if m:
                deps.add(m.group(2), "manifest", False, path, i + 1)
        return
    if lower == "go.mod":
        block = False
        for i, line in enumerate(lines):
            s = line.split("//")[0].strip()
            mm = re.match(r"^module\s+(\S+)", s)
            if mm:
                deps.go_module = mm.group(1).strip("\"")
                continue
            if re.match(r"^require\s*\($", s):
                block = True
                continue
            if block:
                if s.startswith(")"):
                    block = False
                    continue
                m = re.match(r"^(\S+)\s+v\S+", s)
            else:
                m = re.match(r"^require\s+(\S+)\s+v\S+", s)
            if m:
                deps.add(m.group(1), "manifest", False, path, i + 1)
        return
    if lower == "gemfile":
        for i, line in enumerate(lines):
            m = re.match(r"""^\s*gem\s+['"]([^'"]+)['"]""", line)
            if m:
                deps.add(m.group(1), "manifest", False, path, i + 1)
        return
    if lower.endswith(".csproj"):
        for i, line in enumerate(lines):
            for m in re.finditer(r'<PackageReference\s+Include="([^"]+)"', line):
                deps.add(m.group(1), "manifest", False, path, i + 1)


def _parse_setup_py(src: _Src, deps: _Deps) -> None:
    code = src.code
    if code is None:
        return
    m = re.search(r"\binstall_requires\s*=\s*\[", code)
    if m:
        close = _match(code, m.end() - 1, "[", "]", limit=200000)
        segment_end = close if close > 0 else len(code)
        for sm in re.finditer(r"(['\"])([^'\"\n]+)\1", src.text[m.end():segment_end]):
            name = _pep508_name(sm.group(2))
            if name:
                deps.add(name, "manifest", False, src.path, src.line_of(m.end() + sm.start(2)))
    for sm in re.finditer(r"['\"][\w.-]+\s*=\s*([\w.]+:[\w.]+)['\"]", src.text):
        if src.code[sm.start()] == src.text[sm.start()]:
            deps.scripts.append((src.path, sm.group(1)))


_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([^;]+)")
_PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*)([A-Za-z_][\w.]*)?[ \t]+import\b")
_JS_IMPORT_FROM = re.compile(r"(?<![\w$.])(?:from|import)[ \t]*(['\"])([^'\"\n]+)\1")
_JS_IMPORT_CALL = re.compile(r"(?<![\w$.])(?:require|import)[ \t]*\([ \t]*(['\"])([^'\"\n]+)\1[ \t]*\)")
# Java ends an import with ';'; Kotlin does not and may alias it ("import a.b.C as D").
_JAVA_IMPORT = re.compile(r"(?m)^[ \t]*import[ \t]+(static[ \t]+)?([\w$.]+?)(\.\*)?(?:[ \t]+as[ \t]+\w+)?[ \t]*;?[ \t]*$")
_JAVA_PACKAGE = re.compile(r"(?m)^[ \t]*package[ \t]+([\w$.]+)[ \t]*;?")
_RUST_USE = re.compile(r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)?(?:use|extern[ \t]+crate)[ \t]+(?:::)?([A-Za-z_]\w*)")
_CS_USING = re.compile(r"(?m)^[ \t]*(?:global[ \t]+)?using[ \t]+(?:static[ \t]+)?(?:[A-Za-z_]\w*[ \t]*=[ \t]*)?"
                       r"([A-Za-z_][\w.]*)[ \t]*;")
_CS_NAMESPACE_DECL = re.compile(r"(?m)^[ \t]*namespace[ \t]+([A-Za-z_][\w.]*)")
_RB_REQUIRE = re.compile(r"(?m)^[ \t]*(require|require_relative|load)[ \t]*\(?[ \t]*(['\"])([^'\"\n]+)\2")
_PHP_USE = re.compile(r"(?m)^[ \t]*use[ \t]+(?:(?:function|const)[ \t]+)?\\?([A-Za-z_]\w*)((?:\\[A-Za-z_]\w*)*)")
_PHP_NAMESPACE = re.compile(r"(?m)^[ \t]*namespace[ \t]+\\?([A-Za-z_]\w*)")
_SWIFT_IMPORT = re.compile(r"(?m)^[ \t]*(?:@testable[ \t]+|@_exported[ \t]+|@preconcurrency[ \t]+)*import[ \t]+"
                           r"(?:(?:class|struct|enum|protocol|typealias|func|var|let)[ \t]+)?([A-Za-z_]\w*)")
_C_INCLUDE = re.compile(r"(?m)^[ \t]*(#)[ \t]*include[ \t]*([<\"])([^>\"\n]+)[>\"]")
_GO_IMPORT_LINE = re.compile(r"^[ \t]*(?:import[ \t]+)?(?:[\w.]+[ \t]+)?\"([^\"\n]+)\"")


def _py_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    lines = src.code_lines()
    for i in range(min(src.n, len(lines))):
        cl = lines[i]
        if "import" not in cl or _open(src.opens, i):
            continue
        for stmt in cl.split(";"):
            names: List[str] = []
            m = _PY_FROM.match(stmt)
            if m:
                if not m.group(1) and m.group(2):
                    names.append(m.group(2))
            else:
                m = _PY_IMPORT.match(stmt)
                if m:
                    for part in m.group(1).split(","):
                        pm = re.match(r"\s*([A-Za-z_][\w.]*)", part)
                        if pm:
                            names.append(pm.group(1))
            for dotted in names:
                top = dotted.split(".")[0]
                if top and top not in local:
                    deps.add(top, "import", top in _PY_STDLIB, src.path, i + 1)


def _js_imports(src: _Src, deps: _Deps, local_dirs: Set[str]) -> None:
    text, code = src.text, src.code or ""
    for rx in (_JS_IMPORT_FROM, _JS_IMPORT_CALL):
        for m in rx.finditer(text):
            if code[m.start()] != text[m.start()] or code[m.start(1)] != m.group(1):
                continue
            spec = m.group(2).strip()
            if not spec or spec.startswith((".", "/", "http:", "https:", "data:", "file:", "#", "~", "@/")):
                continue
            std = False
            if spec.startswith("node:"):
                spec, std = spec[5:], True
            parts = spec.split("/")
            if spec.startswith("@"):
                if len(parts) < 2 or not parts[1]:
                    continue
                name = parts[0] + "/" + parts[1]
            else:
                name = parts[0]
            if not name or (not std and name in local_dirs):
                continue
            deps.add(name, "import", std or name in _NODE_BUILTINS, src.path, src.line_of(m.start(2)))


def _java_imports(src: _Src, deps: _Deps, local_packages: Set[str]) -> None:
    for m in _JAVA_IMPORT.finditer(src.code or ""):
        segments = m.group(2).split(".")
        if src.lang == "kotlin" and not m.group(3) and len(segments) > 1:
            segments = segments[:-1]   # the imported element may be a lower-case function or property
        package: List[str] = []
        for seg in segments:
            if seg[:1].isupper():
                break
            package.append(seg)
        if not package:
            continue
        name = ".".join(package)
        if name in local_packages or any(name.startswith(p + ".") or p.startswith(name + ".")
                                         for p in local_packages):
            continue
        std = (name + ".").startswith(_JAVA_STD_PREFIXES)
        deps.add(name, "import", std, src.path, src.line_of(m.start(2)))


def _c_std_header(name: str) -> bool:
    return name in _C_HEADERS or name in _CPP_HEADERS or name in _SYSTEM_HEADERS or \
        name.startswith(_SYSTEM_HEADER_DIRS)


def _c_includes(src: _Src, deps: _Deps, suffixes: Set[str]) -> None:
    code = src.code or ""
    for m in _C_INCLUDE.finditer(src.text):
        if code[m.start(1)] != "#":
            continue
        name = m.group(3).strip()
        norm = posixpath.normpath(name) if name else name
        while norm.startswith("../"):
            norm = norm[3:]
        local = norm in suffixes
        if m.group(2) == "<":
            if not local:
                deps.add(name, "include", _c_std_header(name), src.path, src.line_of(m.start(3)))
        elif not local and "/" in norm and not norm.startswith("."):
            deps.add(name, "include", _c_std_header(name), src.path, src.line_of(m.start(3)))


def _go_imports(src: _Src, deps: _Deps) -> None:
    code = src.code or ""
    lines = src.lines
    in_block = False
    for i, cl in enumerate(src.code_lines()[:src.n]):
        s = cl.strip()
        if not in_block and re.match(r"^import\s*\($", s):
            in_block = True
            continue
        if in_block and s.startswith(")"):
            in_block = False
            continue
        if not in_block and not s.startswith("import "):
            continue
        m = _GO_IMPORT_LINE.match(_nocr(lines[i]))
        if not m:
            continue
        pos = src.starts[i] + m.start(1) - 1
        if pos >= len(code) or code[pos] != '"':
            continue
        name = m.group(1)
        if deps.go_module and (name == deps.go_module or name.startswith(deps.go_module + "/")):
            continue
        deps.add(name, "import", "." not in name.split("/")[0], src.path, i + 1)


class _ImportContext(object):
    """What decides whether an import names the repository itself: its own modules, top-level
    folders, file path suffixes (C includes), declared Java/Kotlin packages, C# and PHP namespaces,
    Rust modules, Ruby library files and Swift targets."""

    def __init__(self, files: List[FileInfo]):
        paths = [f.path for f in files]
        self.py_local: Set[str] = set()
        for p in paths:
            if p.endswith((".py", ".pyw", ".pyi")):
                parts = p.split("/")
                self.py_local.update(parts[:-1])
                self.py_local.add(parts[-1].rsplit(".", 1)[0])
        self.local_dirs = {p.split("/")[0] for p in paths if "/" in p}
        self.local_dirs |= {p.split("/")[1] for p in paths if p.startswith("src/") and p.count("/") >= 2}
        self.suffixes: Set[str] = set()
        for p in paths:
            parts = p.split("/")
            for k in range(len(parts)):
                self.suffixes.add("/".join(parts[k:]))
        self.java_packages: Set[str] = set()   # filled while the files are read
        self.cs_namespaces: Set[str] = set()   # idem
        self.php_namespaces: Set[str] = set()  # idem (top segment)
        self.rust_local: Set[str] = set()      # src/<mod>.rs, src/<mod>/mod.rs, crate names
        self.ruby_local: Set[str] = set()      # lib/<name>.rb, lib/<name>/
        self.swift_local: Set[str] = set()     # Sources/<Target>, Tests/<Target>, target names
        for p in paths:
            parts = p.split("/")
            if p.endswith(".rs"):
                stem = parts[-1][:-3]
                self.rust_local.add(stem)
                self.rust_local.update(parts[:-1])
            elif p.endswith(".rb") and parts[0] == "lib" and len(parts) >= 2:
                self.ruby_local.add(parts[1][:-3] if len(parts) == 2 else parts[1])
            elif parts[0] in ("Sources", "Tests", "Source") and len(parts) >= 3:
                self.swift_local.add(parts[1])
        self.rust_local -= {"main", "lib", "mod"}


def _file_imports(src: _Src, deps: _Deps, ctx: _ImportContext) -> None:
    """Imports of one code or test file (Java, Kotlin, C# and PHP imports wait for every declared
    package or namespace, see _late_imports)."""
    if src.lang == "python":
        _py_imports(src, deps, ctx.py_local)
    elif src.lang in ("javascript", "typescript"):
        _js_imports(src, deps, ctx.local_dirs)
    elif src.lang in ("java", "kotlin"):
        ctx.java_packages.update(m.group(1) for m in _JAVA_PACKAGE.finditer(src.code or ""))
    elif src.lang == "csharp":
        ctx.cs_namespaces.update(m.group(1) for m in _CS_NAMESPACE_DECL.finditer(src.code or ""))
    elif src.lang == "php":
        ctx.php_namespaces.update(m.group(1) for m in _PHP_NAMESPACE.finditer(src.code or ""))
    elif src.lang in ("c", "cpp"):
        _c_includes(src, deps, ctx.suffixes)
    elif src.lang == "go":
        _go_imports(src, deps)
    elif src.lang == "rust":
        _rust_imports(src, deps, ctx.rust_local | deps.local_names)
    elif src.lang == "ruby":
        _ruby_imports(src, deps, ctx.ruby_local | deps.local_names)
    elif src.lang == "swift":
        _swift_imports(src, deps, ctx.swift_local | deps.local_names)


def _late_imports(src: _Src, deps: _Deps, ctx: _ImportContext) -> None:
    """Imports that need every declared package or namespace of the repository first."""
    if src.lang in ("java", "kotlin"):
        _java_imports(src, deps, ctx.java_packages)
    elif src.lang == "csharp":
        _cs_imports(src, deps, ctx.cs_namespaces | deps.local_names)
    elif src.lang == "php":
        _php_imports(src, deps, ctx.php_namespaces | deps.local_names)


def _rust_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    for m in _RUST_USE.finditer(src.code or ""):
        name = m.group(1)
        if name in _RUST_SKIP or name in local:
            continue
        hyphenated = name.replace("_", "-")   # Cargo.toml says "doc-comment", the code says doc_comment
        if hyphenated != name and hyphenated in deps.items:
            name = hyphenated
        deps.add(name, "import", name in _RUST_STD, src.path, src.line_of(m.start(1)))


def _cs_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    for m in _CS_USING.finditer(src.code or ""):
        name = m.group(1)
        if name in local or any(name.startswith(p + ".") or p.startswith(name + ".") for p in local):
            continue
        std = name == "System" or name.startswith(tuple(p + "." for p in _CS_STD_PREFIXES)) or \
            name in _CS_STD_PREFIXES
        deps.add(name, "import", std, src.path, src.line_of(m.start(1)))


def _ruby_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    text, code = src.text, src.code or ""
    for m in _RB_REQUIRE.finditer(text):
        if code[m.start(1):m.end(1)] != m.group(1) or code[m.start(2)] != m.group(2):
            continue   # inside a comment or a string
        if m.group(1) != "require":
            continue   # require_relative and load name files of the repository
        spec = m.group(3).strip()
        if not spec or spec.startswith((".", "/")):
            continue
        name = spec.split("/")[0]
        if name in local:
            continue
        deps.add(name, "import", name in _RUBY_STDLIB, src.path, src.line_of(m.start(3)))


def _php_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    code = src.code or ""
    for m in _PHP_USE.finditer(code):
        if code.count("{", 0, m.start()) > code.count("}", 0, m.start()):
            continue   # `use SomeTrait;` inside a class body
        name = m.group(1)
        if name in local:
            continue
        deps.add(name, "import", False, src.path, src.line_of(m.start(1)))


def _swift_imports(src: _Src, deps: _Deps, local: Set[str]) -> None:
    for m in _SWIFT_IMPORT.finditer(src.code or ""):
        name = m.group(1)
        if name in local:
            continue
        deps.add(name, "import", name in _SWIFT_STD, src.path, src.line_of(m.start(1)))


# ===================================================================================== entry points


def _main_blocks(src: _Src, syms: List[_Sym]) -> List[Tuple[int, int]]:
    """(start, end) of the obvious program start inside a file: __main__ blocks, require.main blocks,
    main functions. Runs while the file's masks are still available."""
    found: List[Tuple[int, int]] = []
    lang = src.lang
    if lang == "python" and src.code is not None:
        lines = src.code_lines()
        for i in range(min(src.n, len(lines))):
            if not lines[i].startswith("if") or _open(src.opens, i):
                continue
            m = _PY_MAIN.match(_nocr(src.lines[i]))
            if not m:
                continue
            colon = src.starts[i] + m.end() - 1
            found.append((i + 1, _py_block_end(src, colon, 0)))
    elif lang in ("javascript", "typescript") and src.code is not None:
        for m in _JS_MAIN.finditer(src.code):
            close = _match(src.code, m.end() - 1, "{", "}", limit=200000)
            end = src.line_of(close) if close >= 0 else src.n
            found.append((src.line_of(m.start()), end))
    elif lang == "swift" and src.code is not None:
        # `@main struct App { ... }`: the attributed type is the program start.
        for m in re.finditer(r"(?m)^[ \t]*@main\b", src.code):
            line = src.line_of(m.start())
            hit = next((s for s in syms if line <= s.start_line <= line + 3 and s.kind in _CONTAINER_KINDS), None)
            if hit is not None:
                found.append((hit.start_line, hit.end_line))
    for s in syms:
        if src.is_test or s.test_case or s.name.lower().startswith("test"):
            continue
        if lang in ("c", "cpp", "go", "rust") and s.name == "main" and s.kind == "function":
            found.append((s.start_line, s.end_line))
        elif lang in ("java", "csharp") and s.name in ("main", "Main") and s.kind == "method" and \
                "static" in s.sig.split():
            found.append((s.start_line, s.end_line))
        elif lang == "kotlin" and s.name == "main" and s.kind == "function":
            found.append((s.start_line, s.end_line))
    return found


def _resolve_module(module: str, paths: Set[str]) -> Optional[str]:
    rel = module.replace(".", "/")
    for cand in (rel + ".py", rel + "/__init__.py", "src/" + rel + ".py", "src/" + rel + "/__init__.py"):
        if cand in paths:
            return cand
    return None


def _entry_points(srcs: List[_Src], symbols: List[Symbol], deps: _Deps,
                  main_blocks: Dict[str, List[Tuple[int, int]]]) -> List[TextSpan]:
    by_path = {s.path: s for s in srcs}
    syms_by_path: Dict[str, List[Symbol]] = {}
    for s in symbols:
        syms_by_path.setdefault(s.path, []).append(s)
    spans: Set[Tuple[str, int, int]] = set()

    def add_file(path: str) -> None:
        src = by_path.get(path)
        if src is None or src.n == 0 or src.kind == "test":
            return
        blocks = main_blocks.get(path, [])
        if blocks:
            spans.update((path, a, b) for a, b in blocks)
        else:
            spans.add((path, 1, min(src.n, _ENTRY_SPAN_LINES)))

    for src in srcs:
        if src.kind != "code" or src.n == 0:
            continue
        blocks = main_blocks.get(src.path, [])
        spans.update((src.path, a, b) for a, b in blocks)
        parts = src.path.split("/")
        base = parts[-1]
        stem = base.rsplit(".", 1)[0].lower() if "." in base else base.lower()
        dirs = [d.lower() for d in parts[:-1]]
        head = min(src.n, _ENTRY_SPAN_LINES)
        if base == "__main__.py":
            spans.add((src.path, 1, head))
        elif stem in _ENTRY_STEMS and (len(parts) == 1 or (len(parts) == 2 and parts[0] in ("src", "public"))):
            if src.lang in CODE_LANGUAGES or (src.lang == "html" and stem == "index"):
                if not blocks:
                    spans.add((src.path, 1, head))
        elif blocks or _vendored(src.path) or any(d in _TEST_DIRS or d.endswith(_TEST_DIR_SUFFIXES) for d in dirs):
            continue
        elif src.lang in _DEEP_ENTRY_STEMS.get(stem, ()) and len(parts) <= 4:
            spans.add((src.path, 1, head))                      # src/App/Program.cs, Sources/App/main.swift
        elif len(parts) == 2 and dirs[0] in _BIN_DIRS and src.lang in CODE_LANGUAGES and src.lang != "shell":
            spans.add((src.path, 1, head))                      # bin/<tool>: a Ruby, PHP or Python script
        elif len(parts) == 3 and parts[0] == "src" and parts[1] == "bin" and src.lang == "rust":
            spans.add((src.path, 1, head))                      # src/bin/<tool>.rs
        elif len(parts) == 3 and parts[0] == "cmd" and stem == "main" and src.lang == "go":
            spans.add((src.path, 1, head))                      # cmd/<tool>/main.go (no func main found)
    paths = set(by_path)
    for _manifest, target in deps.scripts:
        module, _sep, attr = target.partition(":")
        path = _resolve_module(module.strip(), paths)
        if path is None:
            continue
        attr = attr.strip().split(".")[-1]
        hits = [s for s in syms_by_path.get(path, []) if s.name == attr and s.kind in ("function", "method")]
        if hits:
            spans.add((path, hits[0].start_line, hits[0].end_line))
        else:
            add_file(path)
    for target in deps.js_entries:
        for cand in (target, target + ".js", target + ".mjs", target + ".cjs", target + ".ts",
                     target + "/index.js", target + "/index.ts"):
            src = by_path.get(cand)
            if src is not None and src.kind == "code" and src.lang in ("javascript", "typescript"):
                add_file(cand)
                break
    clamped: Set[Tuple[str, int, int]] = set()
    for path, a, b in spans:
        n = by_path[path].n
        a = min(max(1, a), n)
        clamped.add((path, a, min(max(a, b), n)))
    out = []
    for path, a, b in sorted(clamped):
        if any(p == path and (x, y) != (a, b) and x <= a and b <= y for p, x, y in clamped):
            continue   # nested inside a wider span of the same file
        out.append(TextSpan(path=path, start_line=a, end_line=b, text=by_path[path].span_text(a, b)))
    return out


# =========================================================================== suspicious, vocabulary


def _suspicious(srcs: List[_Src], blocks: Dict[str, List[Tuple[int, int]]], commits) -> List[TextSpan]:
    out: List[TextSpan] = []
    for src in srcs:
        for a, b in blocks.get(src.path, []):
            a, b = max(1, a), min(b, src.n)
            if a <= b:
                out.append(TextSpan(path=src.path, start_line=a, end_line=b, text=src.span_text(a, b)))
    for c in commits:
        message = c.subject + ("\n" + c.body if c.body else "")
        if sanitize.is_instruction_like(message):
            out.append(TextSpan(path="<commit:%s>" % c.sha, start_line=1, end_line=1, text=message))
    return out


def _vocabulary(files: List[FileInfo], symbols: List[Symbol], constants: List[Constant],
                dependencies: List[Dependency], summary: Optional[TextSpan], headings: List[TextSpan],
                blocks: Dict[str, List[Tuple[int, int]]]) -> List[str]:
    """Terms of identifiers, file names, dependencies and the README summary and headings. Names
    defined inside instruction-like blocks are left out (the summary and headings never overlap them)."""
    texts: Set[str] = set()
    texts.update(s.name for s in symbols if not _in_blocks(s.start_line, blocks.get(s.path, ())))
    texts.update(c.name for c in constants if not _in_blocks(c.line, blocks.get(c.path, ())))
    texts.update(d.name for d in dependencies)
    for f in files:
        if _vendored(f.path):
            continue
        parts = f.path.split("/")
        texts.update(parts[:-1])
        base = parts[-1]
        ext = _ext(base.lower())
        texts.add(base[:len(base) - len(ext)] if ext else base)
    if summary is not None:
        texts.add(summary.text)
    texts.update(h.text for h in headings)
    words: Set[str] = set()
    for text in texts:
        for term in textutil.terms(text):
            if not _NUMERIC_TERM.match(term):
                words.add(term)
    return sorted(words)


def _languages(files: List[FileInfo]) -> Tuple[Dict[str, int], Optional[str]]:
    counts: Dict[str, int] = {}
    for f in files:
        if f.kind in ("code", "test") and f.language in _COUNTED_LANGUAGES:
            counts[f.language] = counts.get(f.language, 0) + f.lines
    languages = {k: counts[k] for k in sorted(counts)}
    pool = [(v, k) for k, v in languages.items() if k in CODE_LANGUAGES and k != "shell"]
    pool = pool or [(v, k) for k, v in languages.items()]
    primary = sorted(pool, key=lambda x: (-x[0], x[1]))[0][1] if pool else None
    return languages, primary


# ========================================================================================== reading


def _select_files(repo_path: str) -> Tuple[List[str], Dict[str, int]]:
    """Tracked regular files on main (capped, sorted) and blob sizes."""
    try:
        modes = gitrepo.ls_tree(repo_path)
    except gitrepo.GitError:
        return [], {}
    regular = [p for p, mode in modes.items() if mode in gitrepo.FILE_MODES and "\n" not in p and "\r" not in p]
    if len(regular) > config.MAX_FILES_ANALYZED:
        regular = sorted(regular, key=_cap_key)[:config.MAX_FILES_ANALYZED]
    sizes: Dict[str, int] = {}
    try:
        out = gitrepo.run(repo_path, ["ls-tree", "-r", "-l", "-z", "main"])
        for entry in out.split(b"\0"):
            meta, _tab, name = entry.partition(b"\t")
            fields = meta.split()
            if len(fields) >= 4 and fields[3].isdigit():
                sizes[name.decode("utf-8", "replace")] = int(fields[3])
    except gitrepo.GitError:
        pass
    return sorted(regular), sizes


def _read_files(repo_path: str, selected: List[str], sizes: Dict[str, int]
                ) -> Tuple[Dict[str, bytes], Dict[str, Tuple[int, bool]]]:
    """Contents of files up to MAX_FILE_BYTES (one batch), and (lines, binary) of larger files."""
    small = [p for p in selected if sizes.get(p, 0) <= config.MAX_FILE_BYTES]
    large = [p for p in selected if sizes.get(p, 0) > config.MAX_FILE_BYTES]
    try:
        blobs = gitrepo.read_blobs(repo_path, small)
    except gitrepo.GitError:
        blobs = {}
    counts: Dict[str, Tuple[int, bool]] = {}
    batches: List[List[str]] = []
    batch: List[str] = []
    batch_bytes = total = 0
    for p in large:
        size = sizes[p]
        if total + size > _LARGE_TOTAL_BYTES:
            break
        total += size
        batch.append(p)
        batch_bytes += size
        if batch_bytes >= _LARGE_BATCH_BYTES:
            batches.append(batch)
            batch, batch_bytes = [], 0
    if batch:
        batches.append(batch)
    for group in batches:
        try:
            data = gitrepo.read_blobs(repo_path, group)
        except gitrepo.GitError:
            continue
        for p in group:
            if p in data:
                counts[p] = (gitrepo.line_count(data[p]), _is_binary(p, data[p]))
    return blobs, counts


def _guarded(label: str, default, func, *args):
    """Run one analysis step; an unexpected failure is recorded in _LAST_ERRORS and `default` used,
    so one odd file or input never stops the preparation of an interview."""
    try:
        return func(*args)
    except Exception as exc:
        _LAST_ERRORS.append((label, "%s: %r" % (getattr(func, "__name__", "step"), exc)))
        return default


def _history(path: str):
    try:
        return gitrepo.log(path)
    except gitrepo.GitError:
        return []


def analyze_repo(name: str, path: str, url: str) -> RepoFacts:
    """Facts about one repository, read from branch `main` through git (never the working tree)."""
    del _LAST_ERRORS[:]
    selected, sizes = _select_files(path)
    blobs, large = _read_files(path, selected, sizes)
    has_cpp = any(_ext(p.rsplit("/", 1)[-1].lower()) in _CPP_EXTS for p in selected)
    files: List[FileInfo] = []
    srcs: List[_Src] = []
    for p in selected:
        data = blobs.pop(p, None)   # each blob is released once it has been decoded
        if data is not None:
            binary = _is_binary(p, data)
            lines = gitrepo.line_count(data)
        elif p in large:
            lines, binary = large[p]
        else:
            continue
        language = _language(p, data, has_cpp)
        info = FileInfo(path=p, lines=lines, language=None if binary else language,
                        kind=_classify(p, binary, language, data), binary=binary)
        files.append(info)
        if data is not None and not binary:
            srcs.append(_Src(info, data.decode("utf-8", "replace")))
    blobs = {}

    blocks: Dict[str, List[Tuple[int, int]]] = {}
    for src in srcs:
        found = _guarded(src.path, [], sanitize.find_blocks, src.text)
        if found:
            blocks[src.path] = found
    readme = _find_readme(files)
    summary: Optional[TextSpan] = None
    headings: List[TextSpan] = []
    readme_src = next((s for s in srcs if s.path == readme), None)
    if readme_src is not None:
        summary = _guarded("readme", None, _readme_summary, readme_src, blocks.get(readme_src.path, []))
        headings = _guarded("readme", [], _readme_headings, readme_src, blocks.get(readme_src.path, []))

    deps = _Deps()
    context = _ImportContext(files)
    by_path = {s.path: s for s in srcs}
    manifests = sorted(f.path for f in files if _is_manifest(f.path))
    for manifest in manifests:   # first: go.mod names the module that Go imports are checked against
        msrc = by_path.get(manifest)
        if msrc is not None:
            if msrc.code is None and msrc.kind in ("code", "test", "config"):
                _prepare(msrc)
            _guarded(manifest, None, _parse_manifest, msrc, deps)

    # One pass per file while its masks and line lists exist; release() then frees them.
    found_syms: Dict[str, List[_Sym]] = {}
    todo_lines: Dict[str, List[int]] = {}
    candidates: List[Tuple[str, str, str, int]] = []
    main_blocks: Dict[str, List[Tuple[int, int]]] = {}
    for src in srcs:
        if src.code is None and src.kind in ("code", "test", "config"):
            _prepare(src)
        todo_lines[src.path] = _guarded(src.path, [], _todo_lines, src)
        if src.kind in ("code", "test") and src.code is not None:
            syms = _guarded(src.path, [], _symbols_for, src)
            found_syms[src.path] = syms
            candidates.extend(_guarded(src.path, [], _constant_candidates, src, syms))
            _guarded(src.path, None, _file_imports, src, deps, context)
            if src.kind == "code":
                file_blocks = _guarded(src.path, [], _main_blocks, src, syms)
                if file_blocks:
                    main_blocks[src.path] = file_blocks
        src.release()
    for src in srcs:   # Java, Kotlin, C# and PHP imports, now that every declared package is known
        if src.lang in ("java", "kotlin", "csharp", "php") and src.kind in ("code", "test") and src.code is not None:
            _guarded(src.path, None, _late_imports, src, deps, context)
    dependencies = _guarded("dependencies", [], deps.result)
    symbols, test_count = _guarded("symbols", ([], 0), _assemble_symbols, srcs, found_syms)
    constants = _guarded("constants", [], _constants, srcs, symbols, candidates)
    todo_items = _guarded("todo items", [], _todo_items, srcs, todo_lines, blocks)
    entry_points = _guarded("entry points", [], _entry_points, srcs, symbols, deps, main_blocks)
    commits = _guarded("history", [], _history, path)
    suspicious = _guarded("suspicious", [], _suspicious, srcs, blocks, commits)
    languages, primary = _guarded("languages", ({}, None), _languages, files)
    vocabulary = _guarded("vocabulary", [], _vocabulary, files, symbols, constants, dependencies, summary,
                          headings, blocks)

    cache: Dict[str, str] = {}
    budget = _CACHE_BUDGET_BYTES
    for src in srcs:
        if len(src.raw) <= budget:
            cache[src.path] = src.raw
            budget -= len(src.raw)
    return RepoFacts(
        name=name,
        path=path,
        url=url,
        files=files,
        languages=languages,
        primary_language=primary,
        readme=readme,
        readme_summary=summary,
        readme_headings=headings,
        todo_items=todo_items,
        manifests=manifests,
        dependencies=dependencies,
        entry_points=entry_points,
        symbols=symbols,
        constants=constants,
        test_files=[f.path for f in files if f.kind == "test"],
        test_count_static=test_count,
        commits=commits,
        suspicious=suspicious,
        vocabulary=vocabulary,
        cache=cache,
    )


# ============================================================================================ helpers


class _State(object):
    """Lazily built per-RepoFacts indexes (kept outside the dataclass so facts compare equal)."""

    def __init__(self, facts: RepoFacts):
        self.files: Dict[str, FileInfo] = {f.path: f for f in facts.files}
        self.site_index: Optional["_SiteIndex"] = None
        self.main_identifiers: Optional[Set[str]] = None


_STATES: "OrderedDict[int, Tuple[RepoFacts, _State]]" = OrderedDict()
_DIFFS: "OrderedDict[Tuple[str, str], CommitDiff]" = OrderedDict()


def _state(facts: RepoFacts) -> _State:
    key = id(facts)
    hit = _STATES.get(key)
    if hit is not None and hit[0] is facts:
        _STATES.move_to_end(key)
        return hit[1]
    state = _State(facts)
    _STATES[key] = (facts, state)
    while len(_STATES) > 8:
        _STATES.popitem(last=False)
    return state


def read_text(facts: RepoFacts, path: str) -> str:
    """Text of a file on main (cached in facts.cache); "" for binary or unreadable files."""
    cached = facts.cache.get(path)
    if cached is not None:
        return cached
    info = _state(facts).files.get(path)
    if info is not None and info.binary:
        return ""
    data = gitrepo.blob(facts.path, path)
    if data is None or (info is None and b"\0" in data[:8000]):
        return ""
    text = data.decode("utf-8", "replace")
    if len(data) <= config.MAX_FILE_BYTES:   # large files are re-read when needed, not kept
        facts.cache[path] = text
    return text


def read_lines(facts: RepoFacts, path: str) -> List[str]:
    """Lines of a file split on "\\n" with one trailing "" dropped: index i is line i + 1."""
    return _harness_lines(read_text(facts, path))


def _main_identifiers(facts: RepoFacts) -> Set[str]:
    state = _state(facts)
    if state.main_identifiers is None:
        ids: Set[str] = set()
        missing: List[str] = []
        for f in facts.files:
            if f.binary:
                continue
            text = facts.cache.get(f.path)
            if text is None:
                missing.append(f.path)
            else:
                ids.update(_IDENT3.findall(text))
        if missing:
            try:
                for data in gitrepo.read_blobs(facts.path, missing).values():
                    ids.update(_IDENT3.findall(data.decode("utf-8", "replace")))
            except gitrepo.GitError:
                pass
        state.main_identifiers = ids
    return state.main_identifiers


_DIFF_MAX_LINES = 2000   # lines kept per file and side of a commit diff


def _history_file(path: str) -> bool:
    """Files whose changed lines count as history: code and tests. Lock files, data, documents,
    configuration and vendored code are left out of commit diffs (a `package-lock.json` rewrite holds
    thousands of identifiers nobody wrote)."""
    if _vendored(path):
        return False
    lower = path.rsplit("/", 1)[-1].lower()
    return _classify(path, _ext(lower) in _BINARY_EXTS, _language(path, None, True)) in ("code", "test")


def commit_diff(facts: RepoFacts, sha: str) -> CommitDiff:
    """Added and removed lines of one commit (cached), for code and test files only, at most
    _DIFF_MAX_LINES per file and side. `identifiers_removed` only holds identifiers that no longer
    exist anywhere on main (history-only knowledge)."""
    full = sha
    parents = 1
    for c in facts.commits:
        if c.sha == sha or (len(sha) >= 7 and c.sha.startswith(sha)):
            full, parents = c.sha, c.parents
            break
    key = (facts.path, full)
    hit = _DIFFS.get(key)
    if hit is not None:
        _DIFFS.move_to_end(key)
        return hit
    try:
        diff = gitrepo.diff(facts.path, full, parents, _main_identifiers(facts), keep=_history_file,
                            max_lines=_DIFF_MAX_LINES)
    except gitrepo.GitError:
        diff = CommitDiff(sha=full, added={}, removed={}, identifiers_added=[], identifiers_removed=[])
    _DIFFS[key] = diff
    while len(_DIFFS) > 2048:
        _DIFFS.popitem(last=False)
    return diff


_TERM_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_']*|\d+(?:\.\d+)?")   # the word pattern of textutil.terms


class _SiteIndex(object):
    """term -> files index for find_sites. Per-line term sets are computed only for the files a query
    needs, and terms are memoized per token (textutil.terms works token by token, so the union of
    the token terms of a line equals textutil.term_set of that line)."""

    def __init__(self, facts: RepoFacts):
        self.files: List[Tuple[str, str]] = []           # (path, kind)
        self.postings: Dict[str, Set[int]] = {}
        self.by_letter: Dict[str, List[str]] = {}
        self._rows: Dict[int, List[Tuple[int, frozenset, str]]] = {}
        self._memo: Dict[str, frozenset] = {}
        budget = _SITE_MAX_LINES
        for f in facts.files:
            if f.binary or f.kind == "other" or f.lines > budget:
                continue
            budget -= f.lines
            index = len(self.files)
            self.files.append((f.path, f.kind))
            for term in self._terms(read_text(facts, f.path)):
                self.postings.setdefault(term, set()).add(index)
        for term in sorted(self.postings):
            self.by_letter.setdefault(term[:1], []).append(term)

    def _terms(self, text: str) -> Set[str]:
        memo = self._memo
        out: Set[str] = set()
        for token in set(_TERM_TOKEN.findall(textutil.nfkc(text))):
            found = memo.get(token)
            if found is None:
                found = memo[token] = frozenset(textutil.terms(token))
            out |= found
        return out

    def rows(self, facts: RepoFacts, index: int) -> List[Tuple[int, frozenset, str]]:
        rows = self._rows.get(index)
        if rows is None:
            rows = []
            for number, line in enumerate(read_lines(facts, self.files[index][0]), 1):
                pool = self._terms(line)
                if pool:
                    rows.append((number, frozenset(pool), _nocr(line)))
            self._rows[index] = rows
        return rows

    def _matches(self, term: str) -> List[str]:
        out = [term] if term in self.postings else []
        limit = textutil.fuzzy_limit(term)
        if limit:
            for key in self.by_letter.get(term[:1], ()):
                if key != term and abs(len(key) - len(term)) <= limit and textutil.within_distance(term, key, limit):
                    out.append(key)
        return out

    def candidates(self, group: List[str]) -> Set[int]:
        """Files that can hold a line matching the AND-group (a superset; lines are checked later)."""
        result: Optional[Set[int]] = None
        for term in group:
            hits: Set[int] = set()
            for key in self._matches(term):
                hits |= self.postings[key]
            result = hits if result is None else (result & hits)
            if not result:
                break
        result = set(result or ())
        if len(group) > 1:
            for key in self._matches("".join(group)):
                result |= self.postings[key]
        return result


def find_sites(facts: RepoFacts, query_terms: Sequence[str], limit: int = 5,
               kinds: Sequence[str] = ("code", "test", "doc", "config")) -> List[Tuple[str, int, str]]:
    """(path, 1-based line, line text) of lines whose terms contain every query term (typo-tolerant,
    joined words accepted, as textutil.group_present), code before test before doc before config,
    then by path and line.

    `query_terms` must be textutil.terms() output (already normalized and stemmed)."""
    group = [t.lower() for t in query_terms if t and t.strip()]
    if not group or limit <= 0:
        return []
    state = _state(facts)
    if state.site_index is None:
        state.site_index = _SiteIndex(facts)
    index = state.site_index
    wanted = set(kinds)
    order = sorted((_KIND_RANK.get(index.files[i][1], 9), index.files[i][0], i)
                   for i in index.candidates(group) if index.files[i][1] in wanted)
    out: List[Tuple[str, int, str]] = []
    for _rank, path, i in order:
        for number, pool, text in index.rows(facts, i):
            if textutil.group_present(group, pool):
                out.append((path, number, text))
                if len(out) >= limit:
                    return out
    return out


def symbols_named(facts: RepoFacts, name: str) -> List[Symbol]:
    """Symbols with exactly this name; "Class.method" or "Class::method" also match by container."""
    if not name:
        return []
    exact = [s for s in facts.symbols if s.name == name]
    if exact:
        return exact
    for sep in ("::", "."):
        if sep in name:
            container, _sep, short = name.rpartition(sep)
            container = container.rsplit(sep, 1)[-1]
            return [s for s in facts.symbols if s.name == short and s.container == container]
    return []
