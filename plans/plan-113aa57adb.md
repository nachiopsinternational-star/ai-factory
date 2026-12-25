# Plan plan-113aa57adb

- Revision: 2
- Updated: 2026-12-25T07:07:42+00:00
- Goal: Build a 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend with an offline Python compiler and a zero-allocation C++20 runtime executor for TTS engines.
- Kind: development

## Plan

<!-- PLAN:START -->
## Goal
Build a 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend with an offline Python compiler and a zero-allocation C++20 runtime executor for TTS engines.

## Features / Changes
- **Offline FST Compiler (`scripts/build_fst.py`)**: Implement Python script to bootstrap rules via `espeak-ng --ipa`, handle base phonology and slang dictionaries, and output a compact CSR/Double-Array binary (`data/fst/<lang>.bin`) under 40 KB.
- **Production Fst Executor & Pre-Tokenizer (`src/engine/fst_frontend.hpp` & `.cpp`)**: Build a modern C++20 lock-free, zero-heap-allocation traversal engine featuring a zero-allocation pre-tokenizer pass for numbers, currency, math symbols, and punctuation expansion, loading `.bin` files directly into CPU cache to produce flat `PhonemeToken` arrays.
- **Bindings & Integration**: Create a thin TypeScript/WASM or Node N-API binding wrapping `src/engine/fst_frontend.hpp` for integration with higher-level systems.
- **Self-Test Suite (`tests/test_fst.py` & `tests/test_fst.cpp`)**: Implement validation tests ensuring file size < 40 KB, execution speed < 5 microseconds per sentence on 1 core, and exact IPA output for code-switched Kanglish/Hinglish math sentences.

## Subagents (optional)
- compiler-agent: develop `scripts/build_fst.py` and rule bootstrapping
- runtime-agent: develop `src/engine/fst_frontend.cpp`, `src/engine/fst_frontend.hpp`, and lock-free lookup / pre-tokenizer
- test-agent: develop `tests/test_fst.py`, `tests/test_fst.cpp`, and benchmarks

## Notes
- Languages supported initially: `en`, `kn`, `hi`, `ta`, `te`.
- Strict constraints: zero heap allocations in C++ runtime, file size under 40 KB per language pack, execution under 5 microseconds per sentence, consistent file naming using `src/engine/fst_frontend.hpp` and `src/engine/fst_frontend.cpp`.
<!-- PLAN:END -->

## Conversation

### User
Build a 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend for our TTS and singing engine, split into two parts:

1. OFFLINE FST COMPILER (`scripts/build_fst.py` in Python):
- Takes a target language code (e.g., `en`, `kn`, `hi`, `ta`, `te`) and a custom slang/code-switch dictionary (e.g., Kanglish/Hinglish words like "macha", "yaar", "bro" mapped to exact Universal IPA + stress markers `ˈ`, `ˌ`).
- Uses `espeak-ng --ipa` offline as a rule bootstrapper over a core vocabulary + syllabification/stress rules, plus deterministic FST normalization rules for numbers, currency (`₹800` -> `eight hundred rupees`), math symbols (`+`, `=`, `^2`), and punctuation pauses (`<PAUSE_SHORT>`, `<PAUSE_LONG>`).
- Compiles the entire transducer into a flat, deduplicated Compressed Sparse Row (CSR) / Double-Array binary file (`data/fst/<lang>.bin`) under 40 KB per language, with zero external runtime dependencies.

2. PRODUCTION FST EXECUTOR (`src/engine/fst_frontend.cpp` and `.hpp` in modern C++20, plus a thin TypeScript/WASM or Node N-API binding):
- Loads `data/fst/<lang>.bin` directly via a read-only pointer (100% thread-safe, lock-free, zero heap allocations per query so it stays pinned inside CPU L3 cache across 192+ cores).
- Executes longest-match O(N) FST traversal over UTF-8 input text, supporting mid-sentence code-switching (falling back to native Kannada/Hindi/Tamil FST tables when regional slang tokens appear inside English sentences).
- Out

### Architect
We are building a high-performance, 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend. The system is divided into an offline Python compiler that generates compact binary FST packs (`data/fst/<lang>.bin`), a zero-allocation modern C++20 runtime executor for lock-free thread-safe inference, bindings for integration, and a rigorous test suite enforcing strict size (< 40 KB), speed (< 5 microseconds per sentence), and accuracy constraints on mixed-language and code-switched inputs.

The implementation will proceed in four concrete steps: first, setting up the offline Python FST compiler with normalization and espeak-ng bootstrapping; second, implementing the C++20 zero-allocation runtime FST executor; third, writing the bindings and integration layer; and fourth, building the comprehensive test and benchmarking suite.

### User
Follow two strict implementation details:
1. Use `src/engine/fst_frontend.hpp` and `src/engine/fst_frontend.cpp` consistently across all C++ code, bindings, and tests.
2. Keep `data/fst/<lang>.bin` strictly under 40 KB by handling arbitrary number/currency expansion (`₹800` -> `eight hundred rupees`, `200` -> `two hundred`) in a zero-allocation C++ pre-tokenizer pass before running the CSR FST longest-match IPA lookup.

### Architect
We will structure the development of the pure-algorithmic FST Text-to-IPA frontend with complete architectural clarity and rigorous adherence to your constraints. 

To maintain strict adherence to the size limit under 40 KB for `data/fst/<lang>.bin`, complex expansions like arbitrary numbers, math expressions, and currency conversion will be handled via a fast, zero-allocation C++ pre-tokenizer pass in `src/engine/fst_frontend.hpp` and `src/engine/fst_frontend.cpp`, leaving the compressed state machine dedicated entirely to phonetic grapheme-to-phoneme mapping and code-switched slang lexicons. 

The Python compiler (`scripts/build_fst.py`) will bootstrap phonology from `espeak-ng --ipa` for core vocabulary, normalize IPA representations with precise stress markers (`ˈ`, `ˌ`), and serialize compact Compressed Sparse Row (CSR) / Double-Array binary tables. The C++20 engine will operate entirely lock-free with zero heap allocations, ensuring sub-microsecond latency and safe concurrent usage across high-core-count servers or embedded TTS runtimes. Bindings will expose this cleanly to higher-level JavaScript/TypeScript environments, and the test suite will rigorously validate performance and cross-language accuracy.
