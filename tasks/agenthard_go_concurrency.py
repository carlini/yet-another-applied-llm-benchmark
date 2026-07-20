"""agenthard_go_concurrency — static Go concurrency review of a 12-file module.

The workspace holds a plausible Go module (`flowd`, go 1.21) whose 12 source
files each either contain exactly one concurrency/memory-model bug from a
10-code taxonomy (BUGS.md) or are clean. No Go toolchain exists in the sandbox,
so nothing can be compiled or race-detected — the agent must *read* the code
with a working knowledge of the Go memory model:

  planted: counter.go GO01 (int incremented outside the mutex that guards the
  sibling map), transfer.go GO02 (AB/BA lock order via concurrent Move(a,b) /
  Move(b,a)), poller.go GO03 (unbuffered send leaks the goroutine on timeout),
  broadcast.go GO04 (loop var captured by goroutine — go.mod says go 1.21, so
  pre-1.22 semantics apply!), batch.go GO05 (wg.Add inside the goroutine),
  merge.go GO06 (every fan-in worker closes the shared out channel),
  registry.go GO07 (Lookup has a value receiver → copies the mutex),
  window.go GO08 (Checkpoint returns append(r.buf, sentinel) — aliases the
  ring's backing array), events.go GO10 (Tag writes to a never-initialized map).

  clean traps: scheduler.go (has the `job := job` per-iteration copy AND stops
  its ticker — GO04/GO09 bait), cache.go (correct RLock/Lock upgrade with
  re-check — looks like broken double-checked locking), limiter.go (semaphore +
  unbuffered done channel that looks leaky but drains exactly).

The go.mod version pin is the deepest discriminator: a model that knows Go
1.22 changed loop-variable scoping must notice go.mod declares 1.21 and still
flag broadcast.go, while not flagging scheduler.go which shadows correctly.

Deliverable: review.csv (file,bug), violating files only, sorted.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic expert code review: a 12-file Go module (go 1.21) where 9 files "
               "each hide exactly one concurrency/memory-model bug (data race, AB/BA "
               "deadlock, goroutine leak, pre-1.22 loop-variable capture, WaitGroup.Add "
               "race, double channel close, copied mutex, slice aliasing, nil-map write) "
               "and 3 files are engineered false-positive bait. No Go toolchain in the "
               "sandbox — pure static reasoning against a 10-code taxonomy, graded "
               "exactly. Version-sensitive: go.mod pins 1.21, so loop-var capture is a "
               "real bug.")

TAGS = ["agent", "expert", "go", "concurrency", "reasoning"]

CORPUS_TARGET_BYTES = 8000


def setup():
    import os

    files = {}

    files["go.mod"] = """\
module github.com/acme/flowd

go 1.21
"""

    files["README.md"] = """\
# flowd

flowd is the ingestion daemon for the acme metrics platform. It tails several
upstream event streams, fans them into per-tenant pipelines, memoizes tenant
metadata lookups, and ships aggregated windows to long-term storage.

The daemon is under review after two production incidents: a checkpoint file
was written with corrupted trailing samples, and one pod slowly accumulated
tens of thousands of parked goroutines over a week before being OOM-killed.
Leadership has asked for a full concurrency review of the package before the
next release train. Reviewers should assume every exported function may be
called concurrently from multiple goroutines unless its comment says otherwise.

Build note: CI vendors its own toolchain; developer boxes may not have Go
installed. The review is expected to be a static one — see BUGS.md for the
finding taxonomy and reporting format.
"""

    files["BUGS.md"] = """\
# Concurrency review taxonomy

Review every .go file in the module root against the codes below.

Conventions:
- Each file contains AT MOST ONE finding; report the single most fundamental
  one. Several files are deliberately suspicious-looking but correct. Some
  codes may not occur at all.
- go.mod pins the language version. Judge semantics for THAT version.
- Assume exported functions/methods are called concurrently unless documented
  otherwise; assume closures passed in (upstream, write, fn, task, load,
  Notify) may block or take arbitrarily long.

Codes:
- GO01: Data race — shared memory written without synchronization while other
  synchronized or concurrent accesses exist.
- GO02: Deadlock — two or more locks acquirable in inconsistent order by
  concurrent callers.
- GO03: Goroutine leak — a spawned goroutine can block forever on a channel
  operation nothing will complete.
- GO04: Loop-variable capture — a goroutine/closure captures the loop variable
  itself where per-iteration semantics are required (language-version
  dependent).
- GO05: WaitGroup misuse — Add called concurrently with Wait (e.g. inside the
  spawned goroutine) so Wait can return early.
- GO06: Channel close misuse — a channel closed by a receiver, closed more
  than once, or closed while other senders remain.
- GO07: Lock copied by value — a mutex-bearing struct passed/received by value
  so locking operates on a copy.
- GO08: Slice aliasing — append/reslice publishes a slice sharing a backing
  array that another owner keeps mutating, violating a documented immutability
  or isolation expectation.
- GO09: Resource leak — a Ticker/Timer or similar resource created repeatedly
  and never stopped/released.
- GO10: Nil-map write — a map field written without ever being initialized on
  some construction path.
"""

    files["counter.go"] = """\
package flowd

import "sync"

// HitCounter tracks per-route request counts for the admission dashboard.
type HitCounter struct {
	mu     sync.Mutex
	total  int
	routes map[string]int
}

func NewHitCounter() *HitCounter {
	return &HitCounter{routes: make(map[string]int)}
}

// Observe records one hit. Called concurrently from every ingest worker.
func (h *HitCounter) Observe(route string) {
	h.mu.Lock()
	h.routes[route]++
	h.mu.Unlock()
	h.total++
}

// Total reports the number of hits observed so far.
func (h *HitCounter) Total() int {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.total
}
"""

    files["transfer.go"] = """\
package flowd

import "sync"

// Account is a tenant quota ledger entry.
type Account struct {
	mu      sync.Mutex
	ID      string
	Balance int64
}

// Move debits src and credits dst atomically with respect to both accounts.
func Move(src, dst *Account, amount int64) {
	src.mu.Lock()
	defer src.mu.Unlock()
	dst.mu.Lock()
	defer dst.mu.Unlock()
	src.Balance -= amount
	dst.Balance += amount
}

// Settle runs the nightly netting pass between two ledger accounts. The two
// directions are independent, so they run in parallel.
func Settle(a, b *Account) {
	done := make(chan struct{}, 2)
	go func() { Move(a, b, 10); done <- struct{}{} }()
	go func() { Move(b, a, 25); done <- struct{}{} }()
	<-done
	<-done
}
"""

    files["poller.go"] = """\
package flowd

import (
	"context"
	"errors"
	"time"
)

// ErrQuoteTimeout is returned when the upstream quote service is too slow.
var ErrQuoteTimeout = errors.New("quote timed out")

// FetchQuote asks the upstream for a shard-placement quote, but never makes
// the caller wait more than two seconds. upstream may take arbitrarily long.
func FetchQuote(ctx context.Context, upstream func() string) (string, error) {
	ch := make(chan string)
	go func() {
		ch <- upstream()
	}()
	select {
	case q := <-ch:
		return q, nil
	case <-ctx.Done():
		return "", ctx.Err()
	case <-time.After(2 * time.Second):
		return "", ErrQuoteTimeout
	}
}
"""

    files["broadcast.go"] = """\
package flowd

import "sync"

// Subscriber receives pipeline lifecycle events.
type Subscriber interface {
	Notify(event string)
}

// Broadcast fans an event out to every subscriber in parallel and returns
// once every subscriber has been notified.
func Broadcast(event string, subs []Subscriber) {
	var wg sync.WaitGroup
	wg.Add(len(subs))
	for _, s := range subs {
		go func() {
			defer wg.Done()
			s.Notify(event)
		}()
	}
	wg.Wait()
}
"""

    files["batch.go"] = """\
package flowd

import "sync"

// Flush writes every pending batch concurrently and returns when all writes
// have completed.
func Flush(batches [][]byte, write func([]byte) error) {
	var wg sync.WaitGroup
	for i := range batches {
		b := batches[i]
		go func() {
			wg.Add(1)
			defer wg.Done()
			_ = write(b)
		}()
	}
	wg.Wait()
}
"""

    files["merge.go"] = """\
package flowd

// Merge fans several input streams into one output stream. The returned
// channel is closed when the inputs are drained.
func Merge(inputs []<-chan int) <-chan int {
	out := make(chan int)
	for _, in := range inputs {
		in := in
		go func() {
			for v := range in {
				out <- v
			}
			close(out)
		}()
	}
	return out
}
"""

    files["registry.go"] = """\
package flowd

import "sync"

// Registry maps sink plugin names to constructors.
type Registry struct {
	mu      sync.Mutex
	plugins map[string]func() any
}

func NewRegistry() *Registry {
	return &Registry{plugins: make(map[string]func() any)}
}

// Register installs a plugin constructor. Safe for concurrent use.
func (r *Registry) Register(name string, ctor func() any) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.plugins[name] = ctor
}

// Lookup returns the constructor for name, or nil. Safe for concurrent use.
func (r Registry) Lookup(name string) func() any {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.plugins[name]
}
"""

    files["window.go"] = """\
package flowd

const sentinel = -1.0

// Ring accumulates samples for the current scrape window.
type Ring struct {
	buf []float64
}

func NewRing() *Ring {
	return &Ring{buf: make([]float64, 0, 1024)}
}

// Append records one sample.
func (r *Ring) Append(v float64) {
	r.buf = append(r.buf, v)
}

// Checkpoint returns an immutable snapshot of the samples captured so far,
// terminated by a sentinel. The ring keeps appending afterwards; snapshots
// handed to the uploader must never change once taken.
func (r *Ring) Checkpoint() []float64 {
	return append(r.buf, sentinel)
}
"""

    files["events.go"] = """\
package flowd

// Event is an annotated pipeline occurrence, indexed by its tags.
type Event struct {
	Name string
	tags map[string]string
}

// NewEvent constructs a bare event; tags are attached lazily via Tag.
func NewEvent(name string) *Event {
	return &Event{Name: name}
}

// Tag attaches one searchable label to the event.
func (e *Event) Tag(k, v string) {
	e.tags[k] = v
}

// Lookup returns the value stored under k, if any.
func (e *Event) Lookup(k string) (string, bool) {
	v, ok := e.tags[k]
	return v, ok
}
"""

    files["scheduler.go"] = """\
package flowd

import "time"

// RunEvery invokes fn for every job name at the given cadence until stop is
// closed. Each job gets its own goroutine and ticker.
func RunEvery(interval time.Duration, jobs []string, fn func(string), stop <-chan struct{}) {
	for _, job := range jobs {
		job := job // per-iteration copy (this module pins go 1.21)
		go func() {
			t := time.NewTicker(interval)
			defer t.Stop()
			for {
				select {
				case <-t.C:
					fn(job)
				case <-stop:
					return
				}
			}
		}()
	}
}
"""

    files["cache.go"] = """\
package flowd

import "sync"

// Cache memoizes expensive tenant-metadata lookups.
type Cache struct {
	mu sync.RWMutex
	m  map[string]string
}

func NewCache() *Cache {
	return &Cache{m: make(map[string]string)}
}

// Get returns the cached value for key, computing it with load on a miss.
// Safe for concurrent use.
func (c *Cache) Get(key string, load func(string) string) string {
	c.mu.RLock()
	v, ok := c.m[key]
	c.mu.RUnlock()
	if ok {
		return v
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if v, ok := c.m[key]; ok { // re-check: another writer may have won the race
		return v
	}
	v = load(key)
	c.m[key] = v
	return v
}
"""

    files["limiter.go"] = """\
package flowd

// Parallel runs every task with at most limit in flight and returns when all
// tasks have completed.
func Parallel(tasks []func(), limit int) {
	sem := make(chan struct{}, limit)
	done := make(chan struct{})
	for i := range tasks {
		task := tasks[i]
		sem <- struct{}{}
		go func() {
			defer func() {
				<-sem
				done <- struct{}{}
			}()
			task()
		}()
	}
	for range tasks {
		<-done
	}
}
"""

    for name, content in sorted(files.items()):
        d = os.path.dirname(name)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(name, "w") as f:
            f.write(content)


goal = """\
You are the reviewer assigned to the concurrency audit of the `flowd` Go
module after two production incidents (a corrupted checkpoint and a goroutine
pile-up). See README.md for context.

## Inputs (on disk in your workspace)
- Twelve .go files plus go.mod in the module root — the complete package.
- ./BUGS.md defines the finding taxonomy (GO01..GO10) and the review
  conventions. Read it carefully: at most one finding per file, some files are
  deliberately suspicious-looking but CORRECT, some codes never occur, and the
  language version pinned in go.mod governs the semantics you must apply.

## What makes this hard
There is no Go toolchain in this sandbox — nothing compiles, `go vet` and the
race detector do not exist here. Every finding must come from your own reading
of the Go memory model: what the sync primitives actually guarantee, when a
goroutine can block forever, which loop-variable semantics the pinned language
version uses, what append may share, and which struct copies silently copy
locks. Flagging a correct file fails the review exactly like missing a bug.

## Your deliverable
Write ./review.csv with EXACTLY this header as the first line:

    file,bug

then one row per buggy file — `<filename>,<CODE>` (paths relative to the
module root, e.g. `counter.go`), no spaces, sorted ascending by filename, one
code per file, a single trailing newline. Clean files must not appear.

## Verification
Graded by exact comparison against the reference review. One wrong, missing,
or extra row fails the task. For every candidate finding, articulate to
yourself the exact interleaving or aliasing that breaks — if you cannot, it is
probably one of the traps.
"""


def check():
    import os
    expected = """\
file,bug
batch.go,GO05
broadcast.go,GO04
counter.go,GO01
events.go,GO10
merge.go,GO06
poller.go,GO03
registry.go,GO07
transfer.go,GO02
window.go,GO08
"""
    try:
        if not os.path.exists("review.csv"):
            return False
        with open("review.csv") as f:
            got = f.read()
    except Exception:
        return False
    return got.rstrip("\n") == expected.rstrip("\n")


def _oracle_solve():
    """Reference review (derivations in the module docstring)."""
    rows = [
        ("batch.go", "GO05"),       # wg.Add inside spawned goroutine races Wait
        ("broadcast.go", "GO04"),   # go.mod says 1.21: `s` is shared across iterations
        ("counter.go", "GO01"),     # h.total++ outside h.mu
        ("events.go", "GO10"),      # tags map never initialized; Tag panics
        ("merge.go", "GO06"),       # each worker closes shared out (double close)
        ("poller.go", "GO03"),      # unbuffered ch: sender leaks on timeout path
        ("registry.go", "GO07"),    # value receiver copies the mutex
        ("transfer.go", "GO02"),    # Settle runs Move(a,b) and Move(b,a) concurrently
        ("window.go", "GO08"),      # append aliases r.buf; later Append clobbers sentinel
    ]
    with open("review.csv", "w") as f:
        f.write("file,bug\n")
        for name, code in rows:
            f.write("%s,%s\n" % (name, code))


def _oracle_perturbed():
    """Plausible-but-wrong: falls for the GO04 bait in scheduler.go (missing
    that `job := job` already copies), and excuses counter.go because "the
    mutex is right there" — the two most common human/mid-model mistakes."""
    rows = [
        ("batch.go", "GO05"),
        ("broadcast.go", "GO04"),
        ("events.go", "GO10"),
        ("merge.go", "GO06"),
        ("poller.go", "GO03"),
        ("registry.go", "GO07"),
        ("scheduler.go", "GO04"),   # FALSE POSITIVE
        ("transfer.go", "GO02"),
        ("window.go", "GO08"),
    ]
    with open("review.csv", "w") as f:
        f.write("file,bug\n")
        for name, code in rows:
            f.write("%s,%s\n" % (name, code))


TestAgenthardGoConcurrency = (
    Setup(setup) >> goal >> AgentRun(max_turns=30) >> PyEvaluator(check)
)
