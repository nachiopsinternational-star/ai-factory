# Plan plan-113aa57adb

- Revision: 4
- Updated: 2026-12-25T07:30:01+00:00
- Goal: Build a 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend with an offline Python compiler and a zero-allocation C++20 runtime executor for TTS engines, stri
- Kind: development

## Plan

<!-- PLAN:START -->
## Goal
Build a 100% pure-algorithmic, zero-neural-network Finite-State Transducer (FST) Text-to-IPA frontend with an offline Python compiler and a zero-allocation C++20 runtime executor for TTS engines, strictly as a headless backend library.

## Features / Changes
- **Offline FST Compiler (`scripts/build_fst.py`)**: Python script to bootstrap phonology via `espeak-ng --ipa`, ingest core vocabulary and Kanglish/Hinglish slang lexicons, and serialize compact CSR/Double-Array binary packs (`data/fst/<lang>.bin`) strictly under 40 KB for languages `en`, `kn`, `hi`, `ta`, `te`.
- **C++20 Zero-Allocation Engine (`src/engine/fst_frontend.hpp` & `src/engine/fst_frontend.cpp`)**: Lock-free, zero-heap-allocation traversal engine with an integrated pre-tokenizer handling number expansion, currency (`₹`), math symbols, and punctuation pauses, outputting flat `PhonemeToken` arrays.
- **Node N-API / WASM Bindings**: Thin wrapper around `src/engine/fst_frontend.hpp` for integration with TypeScript/Node.js TTS orchestration layers.
- **Verification Suite (`tests/test_fst.py` & `tests/test_fst.cpp`)**: Automated tests enforcing `< 40 KB` file size, `< 5 microseconds` execution latency per sentence on 1 core, and exact IPA accuracy on code-switched sentences.

## Subagents (optional)
- compiler-agent: develop `scripts/build_fst.py` and rule bootstrapping
- runtime-agent: develop `src/engine/fst_frontend.cpp`, `src/engine/fst_frontend.hpp`, and lock-free lookup / pre-tokenizer
- test-agent: develop `tests/test_fst.py`, `tests/test_fst.cpp`, and benchmarks

## Notes
- Languages supported: `en`, `kn`, `hi`, `ta`, `te`.
- Strict constraints: zero heap allocations in C++ runtime, file size under 40 KB per language pack, execution under 5 microseconds per sentence, strict headless backend implementation without any web/HTML/CSS artifacts.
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

### User
t-5e4e6a84f3 STOP. Do NOT build any website, HTML pages, CSS, shop, cart, or checkout flow (`brand.css`, `shop.html`, `about.html`, `contact.html`, `checkout.html`, `app.js`, `data.js`). 

This is strictly a headless backend engine library (`Module 2A` of our TTS pipeline). Revise the plan to ONLY these 4 steps:
1. `scripts/build_fst.py` — Offline Python compiler generating `data/fst/<lang>.bin` (< 40 KB per language: `en`, `kn`, `hi`, `ta`, `te`) using `espeak-ng --ipa` bootstrapping + Kanglish/Hinglish slang lexicons.
2. `src/engine/fst_frontend.hpp` & `src/engine/fst_frontend.cpp` — Zero-heap-allocation, lock-free C++20 pre-tokenizer (numbers, `₹` currency, math symbols, punctuation pauses) + CSR/Double-Array longest-match FST executor outputting flat `PhonemeToken` arrays.
3. Thin WASM / Node N-API binding wrapping `fst_frontend.hpp` so our TypeScript server/client can call it directly.
4. `tests/test_fst.py` & `tests/test_fst.cpp` — Automated verification asserting `< 40 KB` per `.bin` file, `< 5 microseconds` latency per sentence on 1 core, and exact IPA + pause output on mixed Kanglish/Hinglish math sentences.

Update the plan to ONLY these 4 steps and execute immediately.
MAKE SURE THAT MY WEBSITE NEVER ADOES SUCH THINGS AGSIN

### Architect
Understood. We are strictly focusing on the headless backend FST Text-to-IPA engine library (`Module 2A`), excluding any web interfaces, HTML, CSS, or frontend storefront code. 

The implementation will proceed precisely along the requested four-step architecture:
1. `scripts/build_fst.py`: Offline Python FST compiler bootstrapping via `espeak-ng --ipa`, incorporating regional slang dictionaries (`en`, `kn`, `hi`, `ta`, `te`), and outputting compact binary packs under 40 KB.
2. `src/engine/fst_frontend.hpp` & `src/engine/fst_frontend.cpp`: Modern C++20 zero-heap-allocation, lock-free pre-tokenizer and CSR/Double-Array longest-match FST traversal engine.
3. Node N-API / WASM bindings: Exposing `fst_frontend.hpp` to TypeScript and Node.js environments.
4. `tests/test_fst.py` & `tests/test_fst.cpp`: Rigorous verification suite asserting strict size (< 40 KB), speed (< 5 microseconds per sentence), and exact phonetic/pause outputs.

### User
# Project Guardrails (Read Before Planning)
- **Strict Scope:** Do NOT generate unsolicited HTML websites, storefronts, e-commerce pages (`shop.html`, `checkout.html`, `cart`), marketing pages, or CSS themes unless explicitly asked in the prompt.
- **Zero-Neural-Network Core:** All TTS, prosody, physics, and course-creation engines must be 100% pure-algorithmic, deterministic math/data structures—never import PyTorch, ONNX, TensorFlow, or neural weights.
- **Hot-Path Performance:** Server C++20 runtime paths must use zero heap allocations per query, lock-free read-only pointers, and fit inside CPU L3 cache (< 16 MB total).
- **Self-Verification:** Every task must include automated unit/benchmark tests and must pass before finishing.

### Architect
We acknowledge and strictly enforce all project guardrails: zero web artifacts, zero neural networks, absolute hot-path performance with zero heap allocations in C++20, and rigorous self-verification. 

The plan is updated and locked exclusively to the headless backend FST Text-to-IPA library (`Module 2A`) across the four defined steps. We will now proceed with building and verifying the offline compiler, zero-allocation C++ runtime, bindings, and verification suite.
