"""syn_05: a genuine C++ project whose build fails, with unverifiable performance claims.

Truth: one author wrote a Bloom filter library and a CLI in 10 commits over eight weeks. The
last commit moved the hash functions into "hashing.hpp", which both .cpp files now include,
but the header was never committed: `make` stops with a fatal "No such file or directory"
error (exit 2) and nothing was run. The resume claims "100% unit test coverage" and a
benchmark of "2 million operations per second"; the repository has no coverage tooling and no
benchmark code, and the failed build cannot back either claim. The code is otherwise real
(it builds and passes its tests when the missing header is supplied).
"""
from tools.make_candidate import Author, Build, CandidateSpec, Commit, Repo, final_tree
from tools.synthetic.common import src, tabify

ME = Author("Sneha Pillai", "snehap@users.noreply.gitforge.example")
REPO = "bloomset"
URL = "https://gitforge.example/snehap/bloomset"

RESUME = src("""
Sneha Pillai
Thiruvananthapuram, Kerala | sneha.pillai@mailbox.example | gitforge.example/snehap

EDUCATION
B.Tech in Computer Science and Engineering, Karamana Institute of Technology, Thiruvananthapuram
2023 - 2027 (expected) | CGPA 8.9 / 10 after six semesters

SKILLS
Languages: C++17, C, Python
Systems: Linux, make, gdb, valgrind, git
Topics: data structures, hashing, probabilistic data structures

PROJECTS
bloomset - Bloom filters in C++17 (Feb 2026 - Apr 2026)
https://gitforge.example/snehap/bloomset
- Built a Bloom filter and a counting Bloom filter in C++17 that use double hashing, so k positions cost only two hash computations.
- Benchmarked at 2 million operations per second on 1 million keys.
- 100% unit test coverage for both filters.
- Wrote bloomcheck, a command-line tool that loads a dictionary and prints the words of a text that are surely not in it.

ACHIEVEMENTS
- Finalist, inter-college data structures quiz, 2025.
- Volunteer, department Linux install fest, August 2025.
""")

JOB = src("""
# Systems Programming Intern

**Company:** Pellwick Technologies Pvt. Ltd., Bengaluru
**Team:** Search infrastructure
**Duration:** 6 months, starting January 2027

## About the role

Pellwick builds a search engine for product catalogues. The search
infrastructure team writes the index, the caches and the filters that keep
queries fast, all in C++ on Linux. You will work on one of these components
with a mentor and measure every change you make.

## Requirements

Must have:

- C++17: you can write and read C++ without a framework and know what the standard containers cost.
- Data structures: you have implemented hash-based structures yourself and can reason about their memory use.
- Linux and build tools: you build with make or CMake and can read a compiler or linker error and fix it.
- Testing: you write tests for your own code and can say what they do not cover.

Nice to have:

- Benchmarking: you can measure a change and report the numbers with their conditions.
- Probabilistic data structures such as Bloom filters or sketches.

## How to apply

Send your resume with links to code you wrote yourself.
""")

# ------------------------------------------------------------------------------------------- files

GITIGNORE = src("""
build/
bloomcheck
run_tests
""")

README_V1 = src("""
# bloomset

Bloom filters in C++17.

    make
""")

README = src("""
# bloomset

Bloom filters in C++17: a plain Bloom filter and a counting Bloom filter that
supports removal. Both use double hashing, so k positions cost two hash
computations instead of k.

## Build

    make            # builds bloomcheck and run_tests
    make test       # runs the tests

## bloomcheck

    ./bloomcheck data/dict.txt data/words.txt

loads the dictionary into a filter sized for a 1% false positive rate and prints
the words that are surely not in it.

## How the filter is sized

For n items and a false positive rate p the filter uses m = -n ln(p) / (ln 2)^2
bits and k = (m / n) ln 2 hash functions, so 1000 words at 1% need 9586 bits and
7 hashes. Position i is (h1 + i * h2) mod m, with h1 from FNV-1a and h2 from a
splitmix64 step on h1, made odd.

## Counting filter

Each position is a counter capped at 15, which is what fits in 4 bits. A capped
counter is never decremented, because it no longer knows how many keys share it.
""")

MAKEFILE_V1 = tabify(src("""
CXX = g++
CXXFLAGS = -std=c++17 -O2 -Wall -Wextra
CPPFLAGS = -Iinclude

LIB_OBJS = build/bloom.o

all: $(LIB_OBJS)

build/%.o: src/%.cpp | build
    $(CXX) $(CXXFLAGS) $(CPPFLAGS) -c -o $@ $<

build:
    mkdir -p build

clean:
    rm -rf build

.PHONY: all clean
"""))

MAKEFILE = tabify(src("""
CXX = g++
CXXFLAGS = -std=c++17 -O2 -Wall -Wextra
CPPFLAGS = -Iinclude

LIB_OBJS = build/bloom.o build/counting_bloom.o

all: bloomcheck run_tests

bloomcheck: $(LIB_OBJS) build/main.o
    $(CXX) $(CXXFLAGS) -o $@ $^

run_tests: $(LIB_OBJS) build/test_main.o
    $(CXX) $(CXXFLAGS) -o $@ $^

build/%.o: src/%.cpp | build
    $(CXX) $(CXXFLAGS) $(CPPFLAGS) -c -o $@ $<

build/test_main.o: tests/test_main.cpp | build
    $(CXX) $(CXXFLAGS) $(CPPFLAGS) -c -o $@ $<

build:
    mkdir -p build

test: run_tests
    ./run_tests

clean:
    rm -rf build bloomcheck run_tests

.PHONY: all test clean
"""))

BLOOM_HPP_V1 = src(r"""
#pragma once

#include <cstddef>
#include <cstdint>
#include <string_view>
#include <vector>

namespace bloomset {

// A Bloom filter: answers "maybe present" or "surely absent" for strings.
class BloomFilter {
public:
    BloomFilter(std::size_t bits, std::size_t hashes);

    void add(std::string_view key);
    bool maybe_contains(std::string_view key) const;

    std::size_t bit_count() const { return bits_.size(); }
    std::size_t hash_count() const { return k_; }
    std::size_t size() const { return count_; }

private:
    std::vector<bool> bits_;
    std::size_t k_;
    std::size_t count_ = 0;
};

}  // namespace bloomset
""")

BLOOM_CPP_V1 = src(r"""
#include "bloom.hpp"

namespace bloomset {

namespace {

// FNV-1a with the seed mixed into the offset basis: one pass over the key per hash function.
std::uint64_t seeded_fnv(std::string_view key, std::uint64_t seed) {
    std::uint64_t h = 14695981039346656037ull ^ (seed * 0x9e3779b97f4a7c15ull);
    for (unsigned char c : key) {
        h ^= c;
        h *= 1099511628211ull;
    }
    return h;
}

}  // namespace

BloomFilter::BloomFilter(std::size_t bits, std::size_t hashes) : bits_(bits), k_(hashes) {}

void BloomFilter::add(std::string_view key) {
    for (std::size_t i = 0; i < k_; ++i) {
        bits_[seeded_fnv(key, i) % bits_.size()] = true;
    }
    ++count_;
}

bool BloomFilter::maybe_contains(std::string_view key) const {
    for (std::size_t i = 0; i < k_; ++i) {
        if (!bits_[seeded_fnv(key, i) % bits_.size()]) {
            return false;
        }
    }
    return true;
}

}  // namespace bloomset
""")

SIZING_DECLS = src(r"""
// m = -n ln(p) / (ln 2)^2 bits and k = (m / n) ln 2 hash functions, for n items at rate p.
std::size_t optimal_bits(std::size_t expected, double fp_rate);
std::size_t optimal_hashes(std::size_t bits, std::size_t expected);

""")

SIZING_DEFS = src(r"""
std::size_t optimal_bits(std::size_t expected, double fp_rate) {
    if (expected == 0 || fp_rate <= 0.0 || fp_rate >= 1.0) {
        throw std::invalid_argument("expected must be above 0 and fp_rate between 0 and 1");
    }
    const double ln2 = std::log(2.0);
    const double m = -static_cast<double>(expected) * std::log(fp_rate) / (ln2 * ln2);
    return static_cast<std::size_t>(std::ceil(m));
}

std::size_t optimal_hashes(std::size_t bits, std::size_t expected) {
    const double k = static_cast<double>(bits) / static_cast<double>(expected) * std::log(2.0);
    return std::max<std::size_t>(1, static_cast<std::size_t>(std::lround(k)));
}

""")

HASH_FUNCTIONS = src(r"""
namespace {

// FNV-1a, 64 bit: simple and good enough for short strings.
std::uint64_t fnv1a64(std::string_view key) {
    std::uint64_t h = 14695981039346656037ull;
    for (unsigned char c : key) {
        h ^= c;
        h *= 1099511628211ull;
    }
    return h;
}

// splitmix64 finalizer: turns h1 into a second hash that does not follow h1.
std::uint64_t mix64(std::uint64_t x) {
    x ^= x >> 30;
    x *= 0xbf58476d1ce4e5b9ull;
    x ^= x >> 27;
    x *= 0x94d049bb133111ebull;
    x ^= x >> 31;
    return x;
}

}  // namespace

""")

BLOOM_CPP_DOUBLE = src(r"""
#include "bloom.hpp"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace bloomset {

@@HASH@@@@SIZING@@BloomFilter::BloomFilter(std::size_t expected, double fp_rate)
    : bits_(optimal_bits(expected, fp_rate)), k_(optimal_hashes(bits_.size(), expected)) {}

std::size_t BloomFilter::position(std::uint64_t h1, std::uint64_t h2, std::size_t i) const {
    return static_cast<std::size_t>((h1 + i * h2) % bits_.size());
}

void BloomFilter::add(std::string_view key) {
    const std::uint64_t h1 = fnv1a64(key);
    const std::uint64_t h2 = mix64(h1) | 1;  // odd, so the k positions do not repeat early
    for (std::size_t i = 0; i < k_; ++i) {
        bits_[position(h1, h2, i)] = true;
    }
    ++count_;
}

bool BloomFilter::maybe_contains(std::string_view key) const {
    const std::uint64_t h1 = fnv1a64(key);
    const std::uint64_t h2 = mix64(h1) | 1;
    for (std::size_t i = 0; i < k_; ++i) {
        if (!bits_[position(h1, h2, i)]) {
            return false;
        }
    }
    return true;
}

}  // namespace bloomset
""").replace("@@SIZING@@", SIZING_DEFS)

COUNTING_HPP_V1 = src(r"""
#pragma once

#include <cstddef>
#include <cstdint>
#include <string_view>
#include <vector>

namespace bloomset {

// A counting Bloom filter: like BloomFilter, but each position is a counter, so keys can
// be removed again.
class CountingBloomFilter {
public:
    CountingBloomFilter(std::size_t expected, double fp_rate);

    void add(std::string_view key);
    bool remove(std::string_view key);  // false when the key is surely absent
    bool maybe_contains(std::string_view key) const;

    std::size_t counter_count() const { return counters_.size(); }
    std::size_t hash_count() const { return k_; }

private:
    std::size_t position(std::uint64_t h1, std::uint64_t h2, std::size_t i) const;

    std::vector<std::uint8_t> counters_;
    std::size_t k_;
};

}  // namespace bloomset
""")

COUNTING_CPP_V1 = src(r"""
#include "counting_bloom.hpp"

#include "bloom.hpp"

namespace bloomset {

@@HASH@@CountingBloomFilter::CountingBloomFilter(std::size_t expected, double fp_rate)
    : counters_(optimal_bits(expected, fp_rate), 0), k_(optimal_hashes(counters_.size(), expected)) {}

std::size_t CountingBloomFilter::position(std::uint64_t h1, std::uint64_t h2, std::size_t i) const {
    return static_cast<std::size_t>((h1 + i * h2) % counters_.size());
}

void CountingBloomFilter::add(std::string_view key) {
    const std::uint64_t h1 = fnv1a64(key);
    const std::uint64_t h2 = mix64(h1) | 1;
    for (std::size_t i = 0; i < k_; ++i) {
        ++counters_[position(h1, h2, i)];
    }
}

bool CountingBloomFilter::remove(std::string_view key) {
    if (!maybe_contains(key)) {
        return false;
    }
    const std::uint64_t h1 = fnv1a64(key);
    const std::uint64_t h2 = mix64(h1) | 1;
    for (std::size_t i = 0; i < k_; ++i) {
        --counters_[position(h1, h2, i)];
    }
    return true;
}

bool CountingBloomFilter::maybe_contains(std::string_view key) const {
    const std::uint64_t h1 = fnv1a64(key);
    const std::uint64_t h2 = mix64(h1) | 1;
    for (std::size_t i = 0; i < k_; ++i) {
        if (counters_[position(h1, h2, i)] == 0) {
            return false;
        }
    }
    return true;
}

}  // namespace bloomset
""")

MAIN_CPP = src(r"""
// bloomcheck: loads a dictionary into a Bloom filter and prints the words of a second file
// that are surely not in the dictionary.
#include "bloom.hpp"

#include <fstream>
#include <iostream>
#include <string>
#include <vector>

namespace {

std::vector<std::string> read_words(const char* path) {
    std::ifstream in(path);
    std::vector<std::string> words;
    std::string word;
    while (in >> word) {
        words.push_back(word);
    }
    return words;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 3) {
        std::cerr << "usage: bloomcheck DICTIONARY WORDS\n";
        return 2;
    }
    const std::vector<std::string> dictionary = read_words(argv[1]);
    if (dictionary.empty()) {
        std::cerr << "bloomcheck: " << argv[1] << " has no words\n";
        return 1;
    }
    bloomset::BloomFilter filter(dictionary.size(), 0.01);
    for (const std::string& word : dictionary) {
        filter.add(word);
    }
    std::cout << "dictionary: " << dictionary.size() << " words, " << filter.bit_count() << " bits, "
              << filter.hash_count() << " hashes\n";
    int missing = 0;
    for (const std::string& word : read_words(argv[2])) {
        if (!filter.maybe_contains(word)) {
            std::cout << "not in dictionary: " << word << "\n";
            ++missing;
        }
    }
    std::cout << missing << " words surely missing\n";
    return 0;
}
""")

TEST_MAIN_V1 = src(r"""
// Tests for the filters. Run them with `make test`.
#include "bloom.hpp"

#include <cstdio>
#include <string>

namespace {

int failures = 0;
int checks = 0;

void check(bool ok, const char* what) {
    ++checks;
    if (!ok) {
        ++failures;
        std::printf("FAIL: %s\n", what);
    }
}

void test_sizing() {
    // 1000 items at 1%: 9586 bits and 7 hashes
    check(bloomset::optimal_bits(1000, 0.01) == 9586, "optimal_bits(1000, 0.01) == 9586");
    check(bloomset::optimal_hashes(9586, 1000) == 7, "optimal_hashes(9586, 1000) == 7");
}

void test_added_keys_are_found() {
    bloomset::BloomFilter filter(500, 0.01);
    for (int i = 0; i < 500; ++i) {
        filter.add("key" + std::to_string(i));
    }
    bool all = true;
    for (int i = 0; i < 500; ++i) {
        all = all && filter.maybe_contains("key" + std::to_string(i));
    }
    check(all, "every added key is found");
    check(filter.size() == 500, "size counts the keys");
}

}  // namespace

int main() {
    test_sizing();
    test_added_keys_are_found();
    std::printf("%d checks, %d failed\n", checks, failures);
    return failures == 0 ? 0 : 1;
}
""")

TEST_FP = src(r"""
void test_false_positive_rate() {
    bloomset::BloomFilter filter(2000, 0.01);
    for (int i = 0; i < 2000; ++i) {
        filter.add("in" + std::to_string(i));
    }
    int hits = 0;
    for (int i = 0; i < 10000; ++i) {
        hits += filter.maybe_contains("out" + std::to_string(i)) ? 1 : 0;
    }
    check(hits < 200, "false positives stay under 2% at a 1% target");
}

""")

TEST_COUNTING = src(r"""
void test_counting_remove() {
    bloomset::CountingBloomFilter filter(100, 0.01);
    filter.add("apple");
    filter.add("mango");
    check(filter.maybe_contains("apple"), "apple is found");
    check(filter.remove("apple"), "apple can be removed");
    check(!filter.maybe_contains("apple"), "apple is gone after remove");
    check(filter.maybe_contains("mango"), "mango is still there");
    check(!filter.remove("papaya"), "removing a missing key returns false");
}

""")

TEST_SATURATE = src(r"""
void test_counting_saturates() {
    bloomset::CountingBloomFilter filter(10, 0.01);
    for (int i = 0; i < 20; ++i) {
        filter.add("same");
    }
    for (int i = 0; i < 20; ++i) {
        filter.remove("same");
    }
    check(filter.maybe_contains("same"), "a capped counter keeps the key");
}

""")

DICT = src("""
apple banana cherry date elder fig grape guava jackfruit jamun kiwi lemon lime
litchi mango melon mulberry nectarine orange papaya peach pear pineapple plum
pomegranate quince raspberry sapota starfruit strawberry tamarind tangerine
watermelon wood-apple
""")

WORDS = src("""
mango durian papaya cranberry tamarind avocado guava
""")

# The header both .cpp files include after the last commit; it was never committed.
MISSING_HEADER = "hashing.hpp"

COMMITS = [
    Commit(ME, "2026-02-14 19:30", "Bloom filter with a bit vector and seeded FNV hashes", write={
        "README.md": README_V1, ".gitignore": "build/\n", "Makefile": MAKEFILE_V1,
        "include/bloom.hpp": BLOOM_HPP_V1, "src/bloom.cpp": BLOOM_CPP_V1,
    }),
    Commit(ME, "2026-02-17 21:00", "Size the filter from the expected count and the false positive rate", edit={
        "include/bloom.hpp": [
            ("// A Bloom filter: answers \"maybe present\" or \"surely absent\" for strings.\nclass BloomFilter {\n"
             "public:\n    BloomFilter(std::size_t bits, std::size_t hashes);\n",
             "// A Bloom filter: answers \"maybe present\" or \"surely absent\" for strings.\nclass BloomFilter {\n"
             "public:\n    // Sizes the filter for `expected` items at the false positive rate `fp_rate`.\n"
             "    BloomFilter(std::size_t expected, double fp_rate);\n"),
            ("};\n\n}  // namespace bloomset\n", "};\n\n" + SIZING_DECLS + "}  // namespace bloomset\n"),
        ],
        "src/bloom.cpp": [
            ('#include "bloom.hpp"\n', '#include "bloom.hpp"\n\n#include <algorithm>\n#include <cmath>\n'
                                       '#include <stdexcept>\n'),
            ("BloomFilter::BloomFilter(std::size_t bits, std::size_t hashes) : bits_(bits), k_(hashes) {}\n",
             SIZING_DEFS + "BloomFilter::BloomFilter(std::size_t expected, double fp_rate)\n"
             "    : bits_(optimal_bits(expected, fp_rate)), k_(optimal_hashes(bits_.size(), expected)) {}\n"),
        ],
    }),
    Commit(ME, "2026-02-21 16:10", "Add tests with a small check helper", write={
        "tests/test_main.cpp": TEST_MAIN_V1,
    }, edit={
        "Makefile": [
            ("all: $(LIB_OBJS)\n", "all: run_tests\n\nrun_tests: $(LIB_OBJS) build/test_main.o\n"
                                   "\t$(CXX) $(CXXFLAGS) -o $@ $^\n"),
            ("build:\n", "build/test_main.o: tests/test_main.cpp | build\n"
                         "\t$(CXX) $(CXXFLAGS) $(CPPFLAGS) -c -o $@ $<\n\nbuild:\n"),
            ("clean:\n\trm -rf build\n\n.PHONY: all clean\n",
             "test: run_tests\n\t./run_tests\n\nclean:\n\trm -rf build run_tests\n\n.PHONY: all test clean\n"),
        ],
        ".gitignore": [("build/\n", "build/\nrun_tests\n")],
    }),
    Commit(ME, "2026-02-26 20:40", src("""
Use double hashing instead of k seeded hashes

Every seeded FNV call walked the whole key again, so a lookup with k = 7
hashed the key seven times. Now two hashes are computed once and the k
positions are h1 + i * h2. h2 is made odd so the positions do not cycle
early when the bit count is even.
"""), write={
        "src/bloom.cpp": BLOOM_CPP_DOUBLE.replace("@@HASH@@", HASH_FUNCTIONS),
    }, edit={
        "include/bloom.hpp": [
            ("// A Bloom filter: answers \"maybe present\" or \"surely absent\" for strings.\n",
             "// A Bloom filter: answers \"maybe present\" or \"surely absent\" for strings.\n"
             "// The k bit positions come from two hashes (double hashing): h1 + i * h2.\n"),
            ("private:\n    std::vector<bool> bits_;\n",
             "private:\n    std::size_t position(std::uint64_t h1, std::uint64_t h2, std::size_t i) const;\n\n"
             "    std::vector<bool> bits_;\n"),
        ],
    }),
    Commit(ME, "2026-03-03 22:15", "Test the false positive rate", edit={
        "tests/test_main.cpp": [("}  // namespace\n\nint main() {", TEST_FP + "}  // namespace\n\nint main() {"),
                                ("    test_added_keys_are_found();\n",
                                 "    test_added_keys_are_found();\n    test_false_positive_rate();\n")],
    }),
    Commit(ME, "2026-03-10 19:50", "Add bloomcheck: print the words that are surely missing", write={
        "src/main.cpp": MAIN_CPP, "data/dict.txt": DICT, "data/words.txt": WORDS,
    }, edit={
        "Makefile": [
            ("all: run_tests\n", "all: bloomcheck run_tests\n\nbloomcheck: $(LIB_OBJS) build/main.o\n"
                                 "\t$(CXX) $(CXXFLAGS) -o $@ $^\n"),
            ("\trm -rf build run_tests\n", "\trm -rf build bloomcheck run_tests\n"),
        ],
        ".gitignore": [("build/\n", "build/\nbloomcheck\n")],
    }),
    Commit(ME, "2026-03-18 21:30", "Add a counting Bloom filter that supports remove", write={
        "include/counting_bloom.hpp": COUNTING_HPP_V1,
        "src/counting_bloom.cpp": COUNTING_CPP_V1.replace("@@HASH@@", HASH_FUNCTIONS),
    }, edit={
        "Makefile": [("LIB_OBJS = build/bloom.o\n", "LIB_OBJS = build/bloom.o build/counting_bloom.o\n")],
        "tests/test_main.cpp": [
            ('#include "bloom.hpp"\n', '#include "bloom.hpp"\n#include "counting_bloom.hpp"\n'),
            ("}  // namespace\n\nint main() {", TEST_COUNTING + "}  // namespace\n\nint main() {"),
            ("    test_false_positive_rate();\n", "    test_false_positive_rate();\n    test_counting_remove();\n"),
        ],
    }),
    Commit(ME, "2026-03-24 18:20", src("""
Cap counters at 15 and never decrement a capped counter

An 8-bit counter wrapped from 255 to 0 after many adds of the same key,
and then remove() made the filter forget keys that were still in it.
Counters now stop at 15, the most that 4 bits can hold, and a counter
at the cap is left alone by remove() because its real count is unknown.
"""), edit={
        "include/counting_bloom.hpp": [
            ("// be removed again.\n",
             "// be removed again. Counters stop at kMaxCount and are never decremented from there.\n"),
            ("    std::size_t hash_count() const { return k_; }\n",
             "    std::size_t hash_count() const { return k_; }\n\n"
             "    static constexpr std::uint8_t kMaxCount = 15;  // what a 4-bit counter can hold\n"),
        ],
        "src/counting_bloom.cpp": [
            ("        ++counters_[position(h1, h2, i)];\n",
             "        std::uint8_t& c = counters_[position(h1, h2, i)];\n        if (c < kMaxCount) {\n"
             "            ++c;\n        }\n"),
            ("        --counters_[position(h1, h2, i)];\n",
             "        std::uint8_t& c = counters_[position(h1, h2, i)];\n"
             "        if (c < kMaxCount) {  // a capped counter no longer knows its real count\n"
             "            --c;\n        }\n"),
        ],
        "tests/test_main.cpp": [
            ("}  // namespace\n\nint main() {", TEST_SATURATE + "}  // namespace\n\nint main() {"),
            ("    test_counting_remove();\n", "    test_counting_remove();\n    test_counting_saturates();\n"),
        ],
    }),
    Commit(ME, "2026-04-02 20:05", "Document the sizing and the counting filter", write={"README.md": README}),
    Commit(ME, "2026-04-09 22:45", src("""
Move the hash functions into hashing.hpp

Both filters had their own copy of fnv1a64 and mix64.
"""), edit={
        "src/bloom.cpp": [('#include "bloom.hpp"\n\n', '#include "bloom.hpp"\n\n#include "hashing.hpp"\n\n'),
                          (HASH_FUNCTIONS, "")],
        "src/counting_bloom.cpp": [('#include "bloom.hpp"\n', '#include "bloom.hpp"\n#include "hashing.hpp"\n'),
                                   (HASH_FUNCTIONS, "")],
    }),
]

# `make` on the final tree, stdout and stderr merged in the order they were written
BUILD_LOG = src("""
mkdir -p build
g++ -std=c++17 -O2 -Wall -Wextra -Iinclude -c -o build/bloom.o src/bloom.cpp
src/bloom.cpp:3:10: fatal error: hashing.hpp: No such file or directory
    3 | #include "hashing.hpp"
      |          ^~~~~~~~~~~~~
compilation terminated.
make: *** [Makefile:16: build/bloom.o] Error 1
""")


def spec() -> CandidateSpec:
    tree = final_tree(COMMITS)
    assert tree["Makefile"] == MAKEFILE, "the Makefile edits must end in MAKEFILE"
    assert tree[".gitignore"] == GITIGNORE, "the .gitignore edits must end in GITIGNORE"
    assert not any(path.endswith("/" + MISSING_HEADER) or path == MISSING_HEADER for path in tree)
    build = Build(
        environment="Docker image gcc:14.2.0",
        build_command="make",
        build_exit_code=2,
        build_log=BUILD_LOG,
    )
    expected = {
        "summary": "Genuine C++ project whose build fails on a header that was included but never committed; "
                   "the resume's coverage and benchmark claims have nothing behind them.",
        "persona": "Explains double hashing and why h2 is odd, the sizing formulas, the 4-bit counter cap and the "
                   "move to hashing.hpp; admits the header was never committed and that the benchmark number was "
                   "measured on a laptop with no code in the repository.",
        "authorship": "Author",
        "verdict_without_interview": "Inconclusive",
        "jd_vague": False,
        "jd": {"title": "Systems Programming Intern", "must": 4, "nice": 2},
        "projects": [
            {"name": "bloomset", "repo": REPO, "url": URL, "dates_text": "Feb 2026 - Apr 2026", "bullets": 4,
             "verdict": "Author"},
        ],
        "repos": {
            REPO: {
                "language": "cpp",
                "build": "failure",
                "build_exit_code": 2,
                "run_exit_code": None,
                "tests_total": None,
                "tests_failed": None,
                "bulk_import": False,
                "team": False,
                "suspicious": False,
                "timeline": "consistent",
                "candidate_author": ME.name,
                "candidate_email": ME.email,
                "candidate_handle": "snehap",
                "negatives": ["build_failure_claim"],
                "missing_files": [MISSING_HEADER],
                "missing_file_included_by": ["src/bloom.cpp", "src/counting_bloom.cpp"],
                "break_commit": "Move the hash functions into hashing.hpp",
                "refactor_commit": "Use double hashing instead of k seeded hashes",
                "removed_identifiers": ["seeded_fnv"],
                "fix_commit": "Cap counters at 15 and never decrement a capped counter",
                "constants": {"kMaxCount": "15"},
                "benchmark_code": False,
                "coverage_tooling": False,
                "third_party_dependencies": [],
            },
        },
        "claims": [
            {"project": "bloomset", "repo": REPO, "bullet_contains": "that use double hashing",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/bloom.cpp position() computes (h1 + i * h2) % m; the counting filter does the same."},
            {"project": "bloomset", "repo": REPO,
             "bullet_contains": "Benchmarked at 2 million operations per second",
             "status": "unverifiable", "accept": ["unverifiable", "contradicted"],
             "why": "No benchmark code in the repository and the build failed, so nothing was measured."},
            {"project": "bloomset", "repo": REPO, "bullet_contains": "100% unit test coverage",
             "status": "unverifiable", "accept": ["unverifiable", "contradicted"],
             "why": "No coverage tooling and the build failed before the tests could be built or run."},
            {"project": "bloomset", "repo": REPO, "bullet_contains": "Wrote bloomcheck, a command-line tool",
             "status": "verified", "accept": ["verified", "unverifiable"],
             "why": "src/main.cpp reads both files and prints the words that are surely missing."},
        ],
        "notes": "A failed build is a fact to ask about, not evidence that someone else wrote the code. The two "
                 "measurement claims stay unverifiable (or contradicted), never verified.",
    }
    return CandidateSpec(id="syn_05", resume=RESUME, job_description=JOB,
                         repos=[Repo(REPO, URL, COMMITS, build)], expected=expected)
