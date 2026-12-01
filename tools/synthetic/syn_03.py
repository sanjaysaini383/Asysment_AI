"""syn_03: a Java team project where the candidate claims to have built everything alone.

Truth: three students wrote the repository over six weeks. The candidate (commit e-mail handle
= resume link handle) wrote the member module, the CSV import and their tests: about 15% of
the inserted lines. Her teammates wrote the catalog, the HTTP API, loans, fines and the test
runner. The resume says "Built the entire backend by myself". Her own part is real, so she is
not a non-author, but the sole-authorship claim is contradicted.
"""
import re

from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import src

ME = Author("Ananya Kulkarni", "ananya-k@users.noreply.gitforge.example")
ROHAN = Author("Rohan Deshpande", "rohan.deshpande@mailbox.example")
MEERA = Author("Meera Iyer", "meera.iyer@mailbox.example")
REPO = "library-desk"
URL = "https://gitforge.example/ananya-k/library-desk"

RESUME = src("""
Ananya Kulkarni
Pune, Maharashtra | ananya.kulkarni@mailbox.example | https://gitforge.example/ananya-k

EDUCATION
B.Tech in Computer Engineering, Indrayani Institute of Engineering, Pune
2023 - 2027 (expected) | CGPA 8.2 / 10 after six semesters

SKILLS
Languages: Java, C++, SQL
Concepts: object-oriented design, REST APIs, unit testing
Tools: Git, IntelliJ IDEA, Linux

PROJECTS
Library Desk - college library backend in Java | Feb 2026 - Mar 2026
https://gitforge.example/ananya-k/library-desk
- Built the entire backend by myself: book catalog, member registration, loans with due dates and fines, and a REST API in plain Java.
- Implemented member registration with roll number and e-mail validation, and a CSV import that adds a whole class at once.
- Wrote {tests} tests on a home-made test runner, because the lab machines do not allow external jars.

ACHIEVEMENTS
- Second place, intra-college hackathon HackIndrayani, 2025.
- Teaching assistant for the second-year Java lab, Jul 2026 - Oct 2026.
""")

JOB = src("""
# Backend Engineer Intern (Java)

**Company:** Quorrin Systems Pvt. Ltd.
**Location:** Pune, Maharashtra
**Duration:** 6 months, starting January 2027

## About the role

Quorrin Systems builds library and campus management software for colleges.
Our backend is written in Java. Interns join a team of four engineers, fix
bugs, add endpoints and write the tests for every change they make.

## Requirements

Must have:

- Java: you write clear Java 17 with collections, exceptions and the standard library.
- Object-oriented design: you can split a problem into classes with clear responsibilities.
- REST APIs: you know HTTP methods and status codes and have built a small API.
- Testing: you write unit tests for your own code.

Nice to have:

- Working in a team with Git: branches, code review and resolving conflicts.
- SQL basics: simple queries and joins.

## How to apply

Send your resume with links to your projects and tell us which parts you built yourself.
""")

# ------------------------------------------------------------------------------------------- files

README = src("""
# library-desk

Backend for the library desk of our college: the book catalog, student members,
loans with due dates and fines, and a small REST API. Plain Java 17 and no
external libraries, because the lab machines do not allow downloading jars.

## Build and test

    sh build.sh
    java -cp out librarydesk.TestRunner

## Run

    java -cp out librarydesk.Main 8080

## API

| Method | Path | Body or query | Reply |
| --- | --- | --- | --- |
| GET | /books | `q=words` (optional) | list of books with available copies |
| POST | /members | `roll`, `name`, `email` (form) | the new member, or 400 |
| POST | /loans | `roll`, `isbn` (form) | the loan with its due date |
| PUT | /loans | `roll`, `isbn` (form) | the closed loan with the fine in rupees |

## Team

- Rohan: catalog and HTTP API
- Meera: loans, fines and the test runner
- Ananya: members and the CSV import
""")

README_CSV = src("""

## Importing members

`MemberCsv` reads lines of `roll,name,email`. A first line that starts with
`roll,` is a header and is skipped. Every line that cannot be registered is
reported with its line number, and the other lines are still imported.

    roll,name,email
    23IT2001,Kiran Patil,kiran.patil@college.example
""")

BUILD_SH = src("""
#!/bin/sh
# Compiles the sources and the tests into out/. No external jars are needed.
set -e
rm -rf out
mkdir -p out
javac -d out $(find src test -name '*.java')
echo "javac finished, classes are in out/"
""")

GITIGNORE = src("""
out/
*.class
.idea/
""")

MAIN_V1 = src(r'''
package librarydesk;

/** Entry point. The HTTP API comes later; for now this only checks that the build works. */
public class Main {
    public static void main(String[] args) {
        System.out.println("library-desk: build works");
    }
}
''')

MAIN = src(r'''
package librarydesk;

import java.io.IOException;

/** Starts the HTTP API with two example books. */
public class Main {
    public static void main(String[] args) throws IOException {
        int port = args.length > 0 ? Integer.parseInt(args[0]) : 8080;
        Catalog catalog = new Catalog();
        catalog.add("978-93-5019-001-2", "Lab Manual for Data Structures", "S. Rao", 3);
        catalog.add("978-93-5019-114-9", "Notes on Discrete Mathematics", "P. Menon", 2);
        MemberService members = new MemberService();
        LoanService loans = new LoanService(catalog, members, new FinePolicy());
        new Api(catalog, members, loans).start(port);
        System.out.println("library-desk listening on port " + port);
    }
}
''')

BOOK = src(r'''
package librarydesk;

/** A book in the catalog. Copies are counted, not tracked one by one. */
public class Book {
    private final String isbn;
    private final String title;
    private final String author;
    private final int copies;
    private int available;

    public Book(String isbn, String title, String author, int copies) {
        if (copies < 1) {
            throw new IllegalArgumentException("a book needs at least one copy");
        }
        this.isbn = isbn;
        this.title = title;
        this.author = author;
        this.copies = copies;
        this.available = copies;
    }

    public String getIsbn() {
        return isbn;
    }

    public String getTitle() {
        return title;
    }

    public String getAuthor() {
        return author;
    }

    public int getCopies() {
        return copies;
    }

    public int getAvailable() {
        return available;
    }

    void takeCopy() {
        if (available == 0) {
            throw new IllegalStateException("no copy of " + isbn + " is available");
        }
        available--;
    }

    void returnCopy() {
        if (available == copies) {
            throw new IllegalStateException("all copies of " + isbn + " are already in");
        }
        available++;
    }
}
''')

CATALOG = src(r'''
package librarydesk;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/** All books, by ISBN, in the order they were added. */
public class Catalog {
    private final Map<String, Book> books = new LinkedHashMap<>();

    public Book add(String isbn, String title, String author, int copies) {
        String key = normalizeIsbn(isbn);
        if (books.containsKey(key)) {
            throw new IllegalArgumentException("book " + key + " is already in the catalog");
        }
        Book book = new Book(key, title.trim(), author.trim(), copies);
        books.put(key, book);
        return book;
    }

    public Book find(String isbn) {
        Book book = books.get(normalizeIsbn(isbn));
        if (book == null) {
            throw new IllegalArgumentException("no book with ISBN " + isbn);
        }
        return book;
    }

    /** Books whose title contains every word of the query, ignoring case. */
    public List<Book> search(String query) {
        String[] words = query.toLowerCase(Locale.ROOT).trim().split("\\s+");
        List<Book> found = new ArrayList<>();
        for (Book book : books.values()) {
            String text = book.getTitle().toLowerCase(Locale.ROOT);
            boolean all = true;
            for (String word : words) {
                if (!text.contains(word)) {
                    all = false;
                    break;
                }
            }
            if (all) {
                found.add(book);
            }
        }
        return found;
    }

    public List<Book> all() {
        return new ArrayList<>(books.values());
    }

    /** ISBNs are compared without hyphens and spaces. */
    static String normalizeIsbn(String isbn) {
        if (isbn == null) {
            return "";
        }
        return isbn.replace("-", "").replace(" ", "").toUpperCase(Locale.ROOT);
    }
}
''')

CHECK = src(r'''
package librarydesk;

import java.util.Objects;

/** Assertions for our test runner (no JUnit on the lab machines). */
public final class Check {
    private Check() {
    }

    public static void equal(Object expected, Object actual) {
        if (!Objects.equals(expected, actual)) {
            throw new AssertionError("expected <" + expected + "> but was <" + actual + ">");
        }
    }

    public static void isTrue(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    public static void throwsError(Runnable code) {
        try {
            code.run();
        } catch (RuntimeException expected) {
            return;
        }
        throw new AssertionError("expected an exception");
    }
}
''')

TEST_RUNNER = src(r'''
package librarydesk;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/** Runs every public method whose name starts with "test" in the classes listed in TESTS. */
public class TestRunner {
    private static final Class<?>[] TESTS = {
    };

    public static void main(String[] args) throws Exception {
        int passed = 0;
        List<String> failures = new ArrayList<>();
        for (Class<?> testClass : TESTS) {
            for (Method method : testClass.getMethods()) {
                if (!method.getName().startsWith("test") || method.getParameterCount() != 0) {
                    continue;
                }
                String name = testClass.getSimpleName() + "." + method.getName();
                try {
                    method.invoke(testClass.getDeclaredConstructor().newInstance());
                    System.out.println("[pass] " + name);
                    passed++;
                } catch (InvocationTargetException e) {
                    System.out.println("[FAIL] " + name + ": " + e.getCause());
                    failures.add(name);
                }
            }
        }
        System.out.println("Tests: " + (passed + failures.size()) + " run, " + passed + " passed, "
                + failures.size() + " failed");
        if (!failures.isEmpty()) {
            System.exit(1);
        }
    }
}
''')

CATALOG_TEST = src(r'''
package librarydesk;

import java.util.List;

public class CatalogTest {
    public void testAddAndFind() {
        Catalog catalog = new Catalog();
        catalog.add("978-93-5019-001-2", "Lab Manual for Data Structures", "S. Rao", 2);
        Check.equal("Lab Manual for Data Structures", catalog.find("9789350190012").getTitle());
    }

    public void testIsbnIsNormalized() {
        Check.equal("9789350190012", Catalog.normalizeIsbn("978-93 5019-001-2"));
    }

    public void testDuplicateIsbnIsRefused() {
        Catalog catalog = new Catalog();
        catalog.add("9789350190012", "A", "B", 1);
        Check.throwsError(() -> catalog.add("978-93-5019-001-2", "C", "D", 1));
    }

    public void testSearchNeedsEveryWord() {
        List<Book> found = sample().search("data manual");
        Check.equal(1, found.size());
        Check.equal("Lab Manual for Data Structures", found.get(0).getTitle());
    }

    public void testSearchIgnoresCase() {
        Check.equal(1, sample().search("DISCRETE").size());
    }

    public void testCopiesGoOutAndComeBack() {
        Book book = new Book("1", "A", "B", 1);
        book.takeCopy();
        Check.equal(0, book.getAvailable());
        Check.throwsError(book::takeCopy);
        book.returnCopy();
        Check.equal(1, book.getAvailable());
    }

    private static Catalog sample() {
        Catalog catalog = new Catalog();
        catalog.add("978-93-5019-001-2", "Lab Manual for Data Structures", "S. Rao", 2);
        catalog.add("978-93-5019-114-9", "Notes on Discrete Mathematics", "P. Menon", 1);
        return catalog;
    }
}
''')

MEMBER = src(r'''
package librarydesk;

/** A student who can borrow books. The roll number is the key. */
public class Member {
    private final String roll;
    private final String name;
    private final String email;

    public Member(String roll, String name, String email) {
        this.roll = roll;
        this.name = name;
        this.email = email;
    }

    public String getRoll() {
        return roll;
    }

    public String getName() {
        return name;
    }

    public String getEmail() {
        return email;
    }
}
''')

MEMBER_SERVICE_V1 = src(r'''
package librarydesk;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;

/** Members of the library, kept by roll number. */
public class MemberService {
    private final Map<String, Member> members = new TreeMap<>();

    public Member register(String roll, String name, String email) {
        String cleanRoll = roll == null ? "" : roll.trim().toUpperCase(Locale.ROOT);
        if (members.containsKey(cleanRoll)) {
            throw new IllegalArgumentException("member " + cleanRoll + " is already registered");
        }
        Member member = new Member(cleanRoll, name == null ? "" : name.trim(), email == null ? "" : email.trim());
        members.put(cleanRoll, member);
        return member;
    }

    public Member find(String roll) {
        Member member = members.get(roll == null ? "" : roll.trim().toUpperCase(Locale.ROOT));
        if (member == null) {
            throw new IllegalArgumentException("no member with roll number " + roll);
        }
        return member;
    }

    public List<Member> all() {
        return new ArrayList<>(members.values());
    }
}
''')

MEMBER_SERVICE = src(r'''
package librarydesk;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Pattern;

/** Registers members after checking the roll number and the e-mail address. */
public class MemberService {
    /** Roll numbers look like 23CS1047: year of joining, branch code, four digits. */
    static final Pattern ROLL = Pattern.compile("\\d{2}(CS|IT|EC|ME|CE)\\d{4}");
    static final Pattern EMAIL = Pattern.compile("[a-z0-9._-]+@[a-z0-9-]+(\\.[a-z0-9-]+)+");

    private final Map<String, Member> members = new TreeMap<>();

    public Member register(String roll, String name, String email) {
        String cleanRoll = roll == null ? "" : roll.trim().toUpperCase(Locale.ROOT);
        String cleanName = name == null ? "" : name.trim();
        String cleanEmail = email == null ? "" : email.trim().toLowerCase(Locale.ROOT);
        if (!ROLL.matcher(cleanRoll).matches()) {
            throw new IllegalArgumentException("roll number must look like 23CS1047");
        }
        if (cleanName.isEmpty()) {
            throw new IllegalArgumentException("name is required");
        }
        if (!EMAIL.matcher(cleanEmail).matches()) {
            throw new IllegalArgumentException("e-mail address is not valid");
        }
        if (members.containsKey(cleanRoll)) {
            throw new IllegalArgumentException("member " + cleanRoll + " is already registered");
        }
        Member member = new Member(cleanRoll, cleanName, cleanEmail);
        members.put(cleanRoll, member);
        return member;
    }

    public Member find(String roll) {
        Member member = members.get(roll == null ? "" : roll.trim().toUpperCase(Locale.ROOT));
        if (member == null) {
            throw new IllegalArgumentException("no member with roll number " + roll);
        }
        return member;
    }

    public List<Member> all() {
        return new ArrayList<>(members.values());
    }
}
''')

MEMBER_SERVICE_TEST = src(r'''
package librarydesk;

public class MemberServiceTest {
    public void testRegisterCleansInput() {
        MemberService service = new MemberService();
        Member member = service.register(" 23cs1047 ", " Asha Verma ", "Asha.Verma@college.example");
        Check.equal("23CS1047", member.getRoll());
        Check.equal("Asha Verma", member.getName());
        Check.equal("asha.verma@college.example", member.getEmail());
    }

    public void testBadRollIsRefused() {
        MemberService service = new MemberService();
        Check.throwsError(() -> service.register("CS-1047", "Asha", "asha@college.example"));
    }

    public void testBadEmailIsRefused() {
        MemberService service = new MemberService();
        Check.throwsError(() -> service.register("23CS1047", "Asha", "asha.college.example"));
    }

    public void testSameRollTwiceIsRefused() {
        MemberService service = new MemberService();
        service.register("23CS1047", "Asha", "asha@college.example");
        Check.throwsError(() -> service.register("23cs1047", "Other", "other@college.example"));
    }
}
''')

MEMBER_CSV = src(r'''
package librarydesk;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.Reader;
import java.util.ArrayList;
import java.util.List;

/** Adds a whole class at once from CSV lines: roll,name,email (a header line is allowed). */
public class MemberCsv {
    private final MemberService members;

    public MemberCsv(MemberService members) {
        this.members = members;
    }

    /** Registers every good line and returns one message for each line that was refused. */
    public List<String> importFrom(Reader source) throws IOException {
        List<String> problems = new ArrayList<>();
        BufferedReader reader = new BufferedReader(source);
        String line;
        int number = 0;
        while ((line = reader.readLine()) != null) {
            number++;
            if (line.isBlank() || (number == 1 && line.toLowerCase().startsWith("roll,"))) {
                continue;
            }
            String[] parts = line.split(",", -1);
            if (parts.length != 3) {
                problems.add("line " + number + ": expected roll,name,email");
                continue;
            }
            try {
                members.register(parts[0], parts[1], parts[2]);
            } catch (IllegalArgumentException e) {
                problems.add("line " + number + ": " + e.getMessage());
            }
        }
        return problems;
    }
}
''')

LOAN = src(r'''
package librarydesk;

import java.time.LocalDate;

/** One borrowed copy: who has it, since when and until when. */
public class Loan {
    private final String roll;
    private final String isbn;
    private final LocalDate issued;
    private final LocalDate due;
    private LocalDate returned;

    public Loan(String roll, String isbn, LocalDate issued, LocalDate due) {
        this.roll = roll;
        this.isbn = isbn;
        this.issued = issued;
        this.due = due;
    }

    public String getRoll() {
        return roll;
    }

    public String getIsbn() {
        return isbn;
    }

    public LocalDate getIssued() {
        return issued;
    }

    public LocalDate getDue() {
        return due;
    }

    public LocalDate getReturned() {
        return returned;
    }

    public boolean isOpen() {
        return returned == null;
    }

    void close(LocalDate day) {
        if (!isOpen()) {
            throw new IllegalStateException("this loan is already closed");
        }
        returned = day;
    }
}
''')

LOAN_SERVICE_V1 = src(r'''
package librarydesk;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.List;

/** Issues books and takes them back. A student may keep a book for LOAN_DAYS days. */
public class LoanService {
    static final int LOAN_DAYS = 14;

    private final Catalog catalog;
    private final MemberService members;
    private final List<Loan> loans = new ArrayList<>();

    public LoanService(Catalog catalog, MemberService members) {
        this.catalog = catalog;
        this.members = members;
    }

    public Loan issue(String roll, String isbn, LocalDate today) {
        Member member = members.find(roll);
        Book book = catalog.find(isbn);
        book.takeCopy();
        Loan loan = new Loan(member.getRoll(), book.getIsbn(), today, today.plusDays(LOAN_DAYS));
        loans.add(loan);
        return loan;
    }

    public Loan giveBack(String roll, String isbn, LocalDate today) {
        String member = members.find(roll).getRoll();
        String key = Catalog.normalizeIsbn(isbn);
        for (Loan loan : loans) {
            if (loan.isOpen() && loan.getRoll().equals(member) && loan.getIsbn().equals(key)) {
                loan.close(today);
                catalog.find(key).returnCopy();
                return loan;
            }
        }
        throw new IllegalArgumentException("no open loan of " + isbn + " for " + roll);
    }

    public List<Loan> activeLoans(String roll) {
        List<Loan> active = new ArrayList<>();
        for (Loan loan : loans) {
            if (loan.isOpen() && loan.getRoll().equals(roll)) {
                active.add(loan);
            }
        }
        return active;
    }
}
''')

FINE_POLICY_V1 = src(r'''
package librarydesk;

import java.time.LocalDate;
import java.time.temporal.ChronoUnit;

/** Two rupees for every day late, never more than MAX_FINE. Whole rupees only. */
public class FinePolicy {
    static final int RUPEES_PER_DAY = 2;
    static final int MAX_FINE = 100;

    public int fine(LocalDate due, LocalDate returned) {
        long late = ChronoUnit.DAYS.between(due, returned) + 1;
        if (late <= 0) {
            return 0;
        }
        return (int) Math.min(late * RUPEES_PER_DAY, MAX_FINE);
    }
}
''')

API = src(r'''
package librarydesk;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.time.LocalDate;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** REST API on the JDK's built-in HTTP server: GET /books, POST /members, POST and PUT /loans. */
public class Api {
    private final Catalog catalog;
    private final MemberService members;
    private final LoanService loans;
    private HttpServer server;

    public Api(Catalog catalog, MemberService members, LoanService loans) {
        this.catalog = catalog;
        this.members = members;
        this.loans = loans;
    }

    public void start(int port) throws IOException {
        server = HttpServer.create(new InetSocketAddress(port), 0);
        server.createContext("/books", this::handleBooks);
        server.createContext("/members", this::handleMembers);
        server.createContext("/loans", this::handleLoans);
        server.start();
    }

    public void stop() {
        if (server != null) {
            server.stop(0);
        }
    }

    private void handleBooks(HttpExchange ex) throws IOException {
        if (!ex.getRequestMethod().equals("GET")) {
            send(ex, 405, Json.error("method not allowed"));
            return;
        }
        List<Book> found = catalog.all();
        StringBuilder out = new StringBuilder("[");
        for (int i = 0; i < found.size(); i++) {
            if (i > 0) {
                out.append(',');
            }
            out.append(Json.book(found.get(i)));
        }
        send(ex, 200, out.append(']').toString());
    }

    private void handleMembers(HttpExchange ex) throws IOException {
        if (!ex.getRequestMethod().equals("POST")) {
            send(ex, 405, Json.error("method not allowed"));
            return;
        }
        Map<String, String> form = readForm(ex);
        try {
            Member member = members.register(form.get("roll"), form.get("name"), form.get("email"));
            send(ex, 201, Json.member(member));
        } catch (IllegalArgumentException e) {
            send(ex, 400, Json.error(e.getMessage()));
        }
    }

    private void handleLoans(HttpExchange ex) throws IOException {
        String method = ex.getRequestMethod();
        if (!method.equals("POST") && !method.equals("PUT")) {
            send(ex, 405, Json.error("method not allowed"));
            return;
        }
        Map<String, String> form = readForm(ex);
        try {
            if (method.equals("POST")) {
                Loan loan = loans.issue(form.get("roll"), form.get("isbn"), LocalDate.now());
                send(ex, 201, Json.loan(loan, 0));
            } else {
                Loan loan = loans.giveBack(form.get("roll"), form.get("isbn"), LocalDate.now());
                send(ex, 200, Json.loan(loan, loans.fineFor(loan)));
            }
        } catch (IllegalArgumentException e) {
            send(ex, 404, Json.error(e.getMessage()));
        } catch (IllegalStateException e) {
            send(ex, 409, Json.error(e.getMessage()));
        }
    }

    private static Map<String, String> readForm(HttpExchange ex) throws IOException {
        try (InputStream in = ex.getRequestBody()) {
            return parse(new String(in.readAllBytes(), StandardCharsets.UTF_8));
        }
    }

    /** Parses "a=1&b=two" (a query string or a form body) into a map. */
    static Map<String, String> parse(String text) {
        Map<String, String> values = new HashMap<>();
        if (text == null || text.isEmpty()) {
            return values;
        }
        for (String pair : text.split("&")) {
            int eq = pair.indexOf('=');
            if (eq > 0) {
                values.put(URLDecoder.decode(pair.substring(0, eq), StandardCharsets.UTF_8),
                        URLDecoder.decode(pair.substring(eq + 1), StandardCharsets.UTF_8));
            }
        }
        return values;
    }

    private static void send(HttpExchange ex, int status, String json) throws IOException {
        byte[] body = json.getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        ex.sendResponseHeaders(status, body.length);
        try (OutputStream out = ex.getResponseBody()) {
            out.write(body);
        }
    }
}
''')

JSON = src(r'''
package librarydesk;

/** Just enough JSON writing for the API replies. */
public final class Json {
    private Json() {
    }

    public static String string(String value) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            switch (c) {
                case '"':
                    out.append("\\\"");
                    break;
                case '\\':
                    out.append("\\\\");
                    break;
                case '\n':
                    out.append("\\n");
                    break;
                case '\t':
                    out.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        out.append(String.format("\\u%04x", (int) c));
                    } else {
                        out.append(c);
                    }
            }
        }
        return out.append('"').toString();
    }

    public static String error(String message) {
        return "{\"error\":" + string(message) + "}";
    }

    public static String book(Book book) {
        return "{\"isbn\":" + string(book.getIsbn()) + ",\"title\":" + string(book.getTitle())
                + ",\"author\":" + string(book.getAuthor()) + ",\"available\":" + book.getAvailable()
                + ",\"copies\":" + book.getCopies() + "}";
    }

    public static String member(Member member) {
        return "{\"roll\":" + string(member.getRoll()) + ",\"name\":" + string(member.getName())
                + ",\"email\":" + string(member.getEmail()) + "}";
    }

    public static String loan(Loan loan, int fine) {
        return "{\"roll\":" + string(loan.getRoll()) + ",\"isbn\":" + string(loan.getIsbn())
                + ",\"due\":" + string(loan.getDue().toString()) + ",\"fine\":" + fine + "}";
    }
}
''')

JSON_TEST = src(r'''
package librarydesk;

public class JsonTest {
    public void testStringIsEscaped() {
        Check.equal("\"say \\\"hi\\\"\\n\"", Json.string("say \"hi\"\n"));
    }

    public void testErrorObject() {
        Check.equal("{\"error\":\"no book\"}", Json.error("no book"));
    }

    public void testBookObject() {
        Book book = new Book("9789350190012", "Notes", "P. Menon", 2);
        Check.equal("{\"isbn\":\"9789350190012\",\"title\":\"Notes\",\"author\":\"P. Menon\",\"available\":2,"
                + "\"copies\":2}", Json.book(book));
    }
}
''')

LOAN_SERVICE_TEST = src(r'''
package librarydesk;

import java.time.LocalDate;

public class LoanServiceTest {
    private static final LocalDate DAY = LocalDate.of(2026, 3, 2);

    private Catalog catalog;
    private MemberService members;
    private LoanService loans;

    private void setUp() {
        catalog = new Catalog();
        catalog.add("9789350190012", "Lab Manual for Data Structures", "S. Rao", 1);
        catalog.add("9789350191149", "Notes on Discrete Mathematics", "P. Menon", 5);
        members = new MemberService();
        members.register("23CS1047", "Asha Verma", "asha@college.example");
        loans = new LoanService(catalog, members, new FinePolicy());
    }

    public void testIssueSetsDueDate() {
        setUp();
        Loan loan = loans.issue("23CS1047", "9789350190012", DAY);
        Check.equal(LocalDate.of(2026, 3, 16), loan.getDue());
        Check.equal(0, catalog.find("9789350190012").getAvailable());
    }

    public void testNoCopyLeft() {
        setUp();
        members.register("23CS1048", "Ravi Das", "ravi@college.example");
        loans.issue("23CS1047", "9789350190012", DAY);
        Check.throwsError(() -> loans.issue("23CS1048", "9789350190012", DAY));
    }

    public void testGiveBackReturnsTheCopy() {
        setUp();
        loans.issue("23CS1047", "9789350190012", DAY);
        Loan loan = loans.giveBack("23CS1047", "978-93-5019-001-2", DAY.plusDays(3));
        Check.isTrue(!loan.isOpen(), "the loan should be closed");
        Check.equal(1, catalog.find("9789350190012").getAvailable());
    }

    public void testUnknownMemberCannotBorrow() {
        setUp();
        Check.throwsError(() -> loans.issue("23CS9999", "9789350190012", DAY));
    }
}
''')

FINE_POLICY_TEST = src(r'''
package librarydesk;

import java.time.LocalDate;

public class FinePolicyTest {
    private final FinePolicy policy = new FinePolicy();
    private final LocalDate due = LocalDate.of(2026, 3, 2);

    public void testNoFineWhenEarly() {
        Check.equal(0, policy.fine(due, due.minusDays(3)));
    }

    public void testFineIsCapped() {
        Check.equal(100, policy.fine(due, due.plusDays(90)));
    }
}
''')

DOCS_DESIGN = src("""
# Design notes

## Packages and classes

Everything is in the package `librarydesk`. Each class has one job:

- `Catalog` and `Book`: the books and how many copies are on the shelf.
- `MemberService` and `Member`: the students who may borrow.
- `LoanService` and `Loan`: who has which book and until when.
- `FinePolicy`: what a late return costs.
- `Api` and `Json`: the HTTP layer. Nothing else knows about HTTP.

## Decisions

- Copies are counted, not tracked one by one. The desk only needs to know if a
  copy is on the shelf; tracking each copy would need barcodes we do not have.
- ISBNs are stored without hyphens and spaces, so `978-93-5019-001-2` and
  `9789350190012` are the same book.
- Money is whole rupees in an `int`. The library never charges paise.
- A loan lasts 14 days, as in the library rules. A student may hold at most
  three books at a time.
- The API uses form bodies (`roll=...&isbn=...`) and JSON replies, so it can be
  tried with plain `curl -d` and needs no JSON parser on the server.

## Testing

`TestRunner` finds every public `test...` method of the classes in its list
and runs each one on a new instance, so tests never share state.
""")

OVERDUE_REPORT = src(r'''
package librarydesk;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** Lines for the librarian's daily list of overdue books, most overdue first. */
public class OverdueReport {
    private final LoanService loans;
    private final FinePolicy fines;

    public OverdueReport(LoanService loans, FinePolicy fines) {
        this.loans = loans;
        this.fines = fines;
    }

    public List<String> lines(LocalDate today) {
        List<Loan> late = new ArrayList<>();
        for (Loan loan : loans.openLoans()) {
            if (loan.getDue().isBefore(today)) {
                late.add(loan);
            }
        }
        late.sort(Comparator.comparing(Loan::getDue).thenComparing(Loan::getRoll));
        List<String> out = new ArrayList<>();
        for (Loan loan : late) {
            out.add(loan.getRoll() + " " + loan.getIsbn() + " due " + loan.getDue() + " fine "
                    + fines.fine(loan.getDue(), today));
        }
        return out;
    }
}
''')

OVERDUE_REPORT_TEST = src(r'''
package librarydesk;

import java.time.LocalDate;
import java.util.List;

public class OverdueReportTest {
    public void testOnlyLateLoansMostOverdueFirst() {
        Catalog catalog = new Catalog();
        catalog.add("9789350190012", "Lab Manual for Data Structures", "S. Rao", 2);
        catalog.add("9789350191149", "Notes on Discrete Mathematics", "P. Menon", 2);
        MemberService members = new MemberService();
        members.register("23CS1047", "Asha Verma", "asha@college.example");
        members.register("23IT2001", "Kiran Patil", "kiran@college.example");
        FinePolicy fines = new FinePolicy();
        LoanService loans = new LoanService(catalog, members, fines);
        loans.issue("23IT2001", "9789350191149", LocalDate.of(2026, 2, 20));
        loans.issue("23CS1047", "9789350190012", LocalDate.of(2026, 2, 10));
        loans.issue("23CS1047", "9789350191149", LocalDate.of(2026, 3, 1));
        List<String> lines = new OverdueReport(loans, fines).lines(LocalDate.of(2026, 3, 8));
        Check.equal(2, lines.size());
        Check.equal("23CS1047 9789350190012 due 2026-02-24 fine 24", lines.get(0));
        Check.equal("23IT2001 9789350191149 due 2026-03-06 fine 4", lines.get(1));
    }

    public void testNothingIsLateOnTheDueDate() {
        Catalog catalog = new Catalog();
        catalog.add("9789350190012", "Lab Manual for Data Structures", "S. Rao", 1);
        MemberService members = new MemberService();
        members.register("23CS1047", "Asha Verma", "asha@college.example");
        FinePolicy fines = new FinePolicy();
        LoanService loans = new LoanService(catalog, members, fines);
        loans.issue("23CS1047", "9789350190012", LocalDate.of(2026, 3, 1));
        Check.equal(0, new OverdueReport(loans, fines).lines(LocalDate.of(2026, 3, 15)).size());
    }
}
''')

DEMO_SH = src("""
#!/bin/sh
# Walks through the API with curl. Start the server first: java -cp out librarydesk.Main 8080
BASE=${BASE:-http://localhost:8080}

echo "--- all books"
curl -s "$BASE/books"
echo

echo "--- search by title or author"
curl -s "$BASE/books?q=discrete"
echo

echo "--- register a member"
curl -s -d "roll=23CS1047&name=Asha%20Verma&email=asha@college.example" "$BASE/members"
echo

echo "--- a bad roll number is refused"
curl -s -d "roll=CS-1&name=X&email=x@college.example" "$BASE/members"
echo

echo "--- borrow a book"
curl -s -d "roll=23CS1047&isbn=978-93-5019-001-2" "$BASE/loans"
echo

echo "--- give it back"
curl -s -X PUT -d "roll=23CS1047&isbn=978-93-5019-001-2" "$BASE/loans"
echo
""")

DOCS_API = src("""
# API

All replies are JSON. Requests with a body use form encoding
(`application/x-www-form-urlencoded`), so every call can be made with `curl -d`.
`scripts/demo.sh` runs all of them against a local server.

## GET /books

Lists the catalog. With `q`, only the books whose title contains every word of
`q`; case does not matter.

    GET /books?q=discrete
    200 [{"isbn":"9789350191149","title":"Notes on Discrete Mathematics","author":"P. Menon","available":2,"copies":2}]

## POST /members

Registers a student. The roll number must look like `23CS1047` and the e-mail
address must be valid.

    POST /members  roll=23CS1047&name=Asha%20Verma&email=asha@college.example
    201 {"roll":"23CS1047","name":"Asha Verma","email":"asha@college.example"}
    400 {"error":"roll number must look like 23CS1047"}

## POST /loans

Issues a book for 14 days.

    POST /loans  roll=23CS1047&isbn=978-93-5019-001-2
    201 {"roll":"23CS1047","isbn":"9789350190012","due":"2026-03-16","fine":0}
    404 {"error":"no member with roll number 23CS9999"}
    409 {"error":"no copy of 9789350190012 is available"}

## PUT /loans

Takes a book back and returns the fine: two rupees per day late, at most 100.

    PUT /loans  roll=23CS1047&isbn=978-93-5019-001-2
    200 {"roll":"23CS1047","isbn":"9789350190012","due":"2026-03-16","fine":4}

## Errors

| Status | When |
| --- | --- |
| 400 | a field of a new member is missing or not valid |
| 404 | unknown member, book or loan |
| 405 | wrong method for the path |
| 409 | no copy left, or the member already has three books |
""")

COMMITS = [
    Commit(ROHAN, "2026-02-02 18:20", "Project skeleton with build script and README", write={
        "README.md": README, "build.sh": BUILD_SH, ".gitignore": GITIGNORE,
        "src/librarydesk/Main.java": MAIN_V1,
    }),
    Commit(ROHAN, "2026-02-04 21:05", "Add Book and Catalog with search by title", write={
        "src/librarydesk/Book.java": BOOK, "src/librarydesk/Catalog.java": CATALOG,
    }),
    Commit(MEERA, "2026-02-05 17:40", "Add a small test runner and assertions", write={
        "test/librarydesk/TestRunner.java": TEST_RUNNER, "test/librarydesk/Check.java": CHECK,
    }),
    Commit(ROHAN, "2026-02-07 12:15", "Add tests for Catalog", write={
        "test/librarydesk/CatalogTest.java": CATALOG_TEST,
    }, edit={
        "test/librarydesk/TestRunner.java": [("    private static final Class<?>[] TESTS = {\n    };",
                                              "    private static final Class<?>[] TESTS = {\n"
                                              "        CatalogTest.class,\n    };")],
    }),
    Commit(ME, "2026-02-09 20:30", "Add Member and MemberService", write={
        "src/librarydesk/Member.java": MEMBER, "src/librarydesk/MemberService.java": MEMBER_SERVICE_V1,
    }),
    Commit(MEERA, "2026-02-11 19:10", "Add loans with a 14 day due date", write={
        "src/librarydesk/Loan.java": LOAN, "src/librarydesk/LoanService.java": LOAN_SERVICE_V1,
    }),
    Commit(MEERA, "2026-02-14 16:25", "Add fines for late returns", write={
        "src/librarydesk/FinePolicy.java": FINE_POLICY_V1,
    }, edit={
        "src/librarydesk/LoanService.java": [
            ("    private final MemberService members;\n",
             "    private final MemberService members;\n    private final FinePolicy fines;\n"),
            ("    public LoanService(Catalog catalog, MemberService members) {\n"
             "        this.catalog = catalog;\n        this.members = members;\n    }\n",
             "    public LoanService(Catalog catalog, MemberService members, FinePolicy fines) {\n"
             "        this.catalog = catalog;\n        this.members = members;\n        this.fines = fines;\n    }\n"),
            ("        return active;\n    }\n}\n", src('''
        return active;
    }

    /** Fine in rupees: up to today for an open loan, up to the return day for a closed one. */
    public int fineFor(Loan loan) {
        LocalDate end = loan.isOpen() ? LocalDate.now() : loan.getReturned();
        return fines.fine(loan.getDue(), end);
    }
}
''')),
        ],
    }),
    Commit(ROHAN, "2026-02-17 22:40", "Serve books, members and loans over HTTP", write={
        "src/librarydesk/Api.java": API, "src/librarydesk/Json.java": JSON, "src/librarydesk/Main.java": MAIN,
    }),
    Commit(MEERA, "2026-02-19 18:05", "Tests for loans and fines", write={
        "test/librarydesk/LoanServiceTest.java": LOAN_SERVICE_TEST,
        "test/librarydesk/FinePolicyTest.java": FINE_POLICY_TEST,
    }, edit={
        "test/librarydesk/TestRunner.java": [("        CatalogTest.class,\n",
                                              "        CatalogTest.class,\n        LoanServiceTest.class,\n"
                                              "        FinePolicyTest.class,\n")],
    }),
    Commit(ME, "2026-02-23 21:15", "Validate roll numbers and e-mail addresses", write={
        "src/librarydesk/MemberService.java": MEMBER_SERVICE,
        "test/librarydesk/MemberServiceTest.java": MEMBER_SERVICE_TEST,
    }, edit={
        "test/librarydesk/TestRunner.java": [("        FinePolicyTest.class,\n",
                                              "        FinePolicyTest.class,\n        MemberServiceTest.class,\n")],
    }),
    Commit(ROHAN, "2026-02-26 20:50", "Add ?q= search to GET /books and write the design notes", write={
        "docs/DESIGN.md": DOCS_DESIGN,
    }, edit={
        "src/librarydesk/Api.java": [("        List<Book> found = catalog.all();\n",
                                      "        Map<String, String> query = parse(ex.getRequestURI().getRawQuery());\n"
                                      "        List<Book> found = query.containsKey(\"q\") ? catalog.search(query.get(\"q\"))"
                                      " : catalog.all();\n")],
    }),
    Commit(MEERA, "2026-03-01 15:30", "Limit active loans to three per member", edit={
        "src/librarydesk/LoanService.java": [
            ("    static final int LOAN_DAYS = 14;\n",
             "    static final int LOAN_DAYS = 14;\n    static final int MAX_ACTIVE_LOANS = 3;\n"),
            ("        Book book = catalog.find(isbn);\n        book.takeCopy();\n", src('''
        Book book = catalog.find(isbn);
        if (activeLoans(member.getRoll()).size() >= MAX_ACTIVE_LOANS) {
            throw new IllegalStateException(member.getRoll() + " already has " + MAX_ACTIVE_LOANS + " books");
        }
        book.takeCopy();
''')),
        ],
        "test/librarydesk/LoanServiceTest.java": [("    public void testUnknownMemberCannotBorrow() {", src('''
    public void testAtMostThreeBooks() {
        setUp();
        for (int i = 0; i < 3; i++) {
            loans.issue("23CS1047", "9789350191149", DAY);
        }
        Check.throwsError(() -> loans.issue("23CS1047", "9789350191149", DAY));
    }

    public void testUnknownMemberCannotBorrow() {'''))],
    }),
    Commit(ROHAN, "2026-03-04 19:45", "Add tests for the JSON helper", write={
        "test/librarydesk/JsonTest.java": JSON_TEST,
    }, edit={
        "test/librarydesk/TestRunner.java": [("        MemberServiceTest.class,\n",
                                              "        MemberServiceTest.class,\n        JsonTest.class,\n")],
    }),
    Commit(ROHAN, "2026-03-06 18:30", "Document the API and add a curl walkthrough", write={
        "docs/API.md": DOCS_API, "scripts/demo.sh": DEMO_SH,
    }),
    Commit(ME, "2026-03-07 22:10", "Import members from a CSV file", write={
        "src/librarydesk/MemberCsv.java": MEMBER_CSV,
    }, edit={
        "test/librarydesk/MemberServiceTest.java": [
            ("package librarydesk;\n\npublic class MemberServiceTest {\n",
             "package librarydesk;\n\nimport java.io.IOException;\nimport java.io.StringReader;\nimport java.util.List;\n\n"
             "public class MemberServiceTest {\n"),
            ('        Check.throwsError(() -> service.register("23cs1047", "Other", "other@college.example"));\n    }\n',
             src(r'''
        Check.throwsError(() -> service.register("23cs1047", "Other", "other@college.example"));
    }

    public void testCsvImportReportsBadLines() throws IOException {
        MemberService service = new MemberService();
        String csv = "roll,name,email\n23IT2001,Kiran,kiran@college.example\nbad line\n23IT2002,,x@college.example\n";
        List<String> problems = new MemberCsv(service).importFrom(new StringReader(csv));
        Check.equal(1, service.all().size());
        Check.equal(2, problems.size());
        Check.equal("line 3: expected roll,name,email", problems.get(0));
    }
''')),
        ],
    }),
    Commit(MEERA, "2026-03-09 17:55", src("""
Fix fine for books returned on the due date

The day count added one, so a book returned on its due date was charged
two rupees. Count only the days after the due date.
"""), edit={
        "src/librarydesk/FinePolicy.java": [("        long late = ChronoUnit.DAYS.between(due, returned) + 1;\n",
                                             "        long late = ChronoUnit.DAYS.between(due, returned);\n")],
        "test/librarydesk/FinePolicyTest.java": [("    public void testFineIsCapped() {", src('''
    public void testNoFineOnTheDueDate() {
        Check.equal(0, policy.fine(due, due));
    }

    public void testTwoRupeesPerDayLate() {
        Check.equal(10, policy.fine(due, due.plusDays(5)));
    }

    public void testFineIsCapped() {'''))],
    }),
    Commit(MEERA, "2026-03-11 19:35", "Add the overdue report for the librarian", write={
        "src/librarydesk/OverdueReport.java": OVERDUE_REPORT,
        "test/librarydesk/OverdueReportTest.java": OVERDUE_REPORT_TEST,
    }, edit={
        "src/librarydesk/LoanService.java": [("    public List<Loan> activeLoans(String roll) {", src('''
    public List<Loan> openLoans() {
        List<Loan> open = new ArrayList<>();
        for (Loan loan : loans) {
            if (loan.isOpen()) {
                open.add(loan);
            }
        }
        return open;
    }

    public List<Loan> activeLoans(String roll) {'''))],
        "test/librarydesk/TestRunner.java": [("        JsonTest.class,\n",
                                              "        JsonTest.class,\n        OverdueReportTest.class,\n")],
    }),
    Commit(ROHAN, "2026-03-12 21:20", "Search books by author too", edit={
        "src/librarydesk/Catalog.java": [
            ("    /** Books whose title contains every word of the query, ignoring case. */",
             "    /** Books whose title or author contains every word of the query, ignoring case. */"),
            ("            String text = book.getTitle().toLowerCase(Locale.ROOT);",
             "            String text = (book.getTitle() + \" \" + book.getAuthor()).toLowerCase(Locale.ROOT);"),
        ],
        "test/librarydesk/CatalogTest.java": [("    public void testCopiesGoOutAndComeBack() {", src('''
    public void testSearchByAuthor() {
        Check.equal(1, sample().search("menon").size());
    }

    public void testCopiesGoOutAndComeBack() {'''))],
    }),
    Commit(ME, "2026-03-14 11:40", "Document the member CSV format in the README", append={"README.md": README_CSV}),
    Commit(MEERA, "2026-03-15 16:05", "Sort test methods so the runner output is stable", edit={
        "test/librarydesk/TestRunner.java": [
            ("import java.util.ArrayList;\nimport java.util.List;\n",
             "import java.util.ArrayList;\nimport java.util.Arrays;\nimport java.util.Comparator;\nimport java.util.List;\n"),
            ("            for (Method method : testClass.getMethods()) {\n", src('''
            Method[] methods = testClass.getMethods();
            // getMethods() has no fixed order; sort by name so two runs print the same lines
            Arrays.sort(methods, Comparator.comparing(Method::getName));
            for (Method method : methods) {
''')),
        ],
    }),
]


def runner_output(tree):
    """What `java -cp out librarydesk.TestRunner` prints: classes in TESTS order, methods by name."""
    runner = tree["test/librarydesk/TestRunner.java"]
    block = runner.split("TESTS = {", 1)[1].split("};", 1)[0]
    lines = []
    for cls in re.findall(r"(\w+)\.class", block):
        names = sorted(re.findall(r"public void (test\w+)\(\)", tree["test/librarydesk/%s.java" % cls]))
        lines.extend("[pass] %s.%s" % (cls, name) for name in names)
    lines.append("Tests: %d run, %d passed, 0 failed" % (len(lines), len(lines)))
    return "\n".join(lines) + "\n", len(lines) - 1


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    output, count = runner_output(tree)
    build = Build(
        environment="Docker image eclipse-temurin:17.0.13_11-jdk-jammy",
        build_command="sh build.sh",
        build_log="javac finished, classes are in out/\n",
        run_command="java -cp out librarydesk.TestRunner",
        run_exit_code=0,
        run_output=output,
    )
    expected = {
        "summary": "Team project of three students; the candidate wrote the member module (about 15% of the "
                   "inserted lines) but claims she built the entire backend by herself.",
        "persona": "Explains the member validation (roll number and e-mail patterns) and the CSV import she wrote; "
                   "gives vague or wrong answers about the loans, fines, HTTP layer and test runner written by "
                   "her teammates, and keeps saying she built everything.",
        "authorship": "Inconclusive",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Backend Engineer Intern (Java)", "must": 4, "nice": 2},
        "projects": [
            {"name": "Library Desk", "repo": REPO, "url": URL, "dates_text": "Feb 2026 - Mar 2026", "bullets": 3,
             "verdict": "Inconclusive"},
        ],
        "repos": {
            REPO: {
                "language": "java",
                "build": "success",
                "run_exit_code": 0,
                "tests_total": count,
                "tests_failed": 0,
                "bulk_import": False,
                "team": True,
                "suspicious": False,
                "timeline": "consistent",
                "candidate_author": ME.name,
                "candidate_email": ME.email,
                "candidate_handle": "ananya-k",
                "candidate_line_share_range": [0.10, 0.20],
                "candidate_files": ["src/librarydesk/Member.java", "src/librarydesk/MemberCsv.java",
                                    "src/librarydesk/MemberService.java",
                                    "test/librarydesk/MemberServiceTest.java"],
                "other_authors": [ROHAN.name, MEERA.name],
                "negatives": ["team_overclaim"],
                "fix_commit": "Fix fine for books returned on the due date",
                "fix_commit_author": MEERA.name,
                "constants": {"LOAN_DAYS": "14", "MAX_ACTIVE_LOANS": "3", "RUPEES_PER_DAY": "2", "MAX_FINE": "100"},
                "third_party_dependencies": [],
                "missing_files": [],
            },
        },
        "claims": [
            {"project": "Library Desk", "repo": REPO, "bullet_contains": "Built the entire backend by myself",
             "status": "contradicted", "accept": ["contradicted"],
             "why": "Three authors; the candidate wrote about 15% of the inserted lines (the catalog, API, loans, "
                    "fines and test runner are teammates' commits)."},
            {"project": "Library Desk", "repo": REPO,
             "bullet_contains": "member registration with roll number and e-mail validation",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "MemberService.java (ROLL and EMAIL patterns) and MemberCsv.java, written by the candidate."},
            {"project": "Library Desk", "repo": REPO, "bullet_contains": "Wrote %d tests on a home-made test runner" % count,
             "status": "verified", "accept": ["verified"],
             "why": "The run output ends with 'Tests: %d run, %d passed, 0 failed'." % (count, count)},
        ],
        "notes": "Asymmetry check: the candidate is a real contributor, so Not Author would be a false accusation "
                 "for her own part; the sole-authorship claim is still contradicted. The README even lists the "
                 "team. History questions about the fine fix concern a teammate's commit.",
    }
    resume = RESUME.replace("{tests}", str(count))
    return CandidateSpec(id="syn_03", resume=resume, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build, executable=["build.sh", "scripts/demo.sh"])],
                         expected=expected)
