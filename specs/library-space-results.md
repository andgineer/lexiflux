# Catalog upgrade disk use, January 2027

The [INT8 deployment check](book-chat.md#int8-deployment-check-january-2027)
measured database sizes. This follow-up measured the database and temporary files
together on a disposable, full-size storage fixture.

## Results

The passage migration started with **685,088,768 bytes** and peaked at
**1,721,684,491 bytes** (1,642 MiB), or **988.6 MiB above the starting file**.
The largest observed allocation during this phase was 1,668.1 MiB.
The INT8 database closed at 350,781,440 bytes before adding word counts.

The largest peak came from a **separate maintenance vacuum** after compaction.
It reached **2,006,674,280 bytes** (1,914 MiB), or **1,260.4 MiB above the
starting file**. The normal indexing worker stops after lexical compaction.

| Operation | Samples | Seconds | Peak file bytes | Peak allocated bytes |
| --- | ---: | ---: | ---: | ---: |
| In-place INT8 upgrade including page resize | 2,449 | 24.110 | 1,721,684,491 | 1,749,086,208 |
| MOBI conversion and tokenization | 256 | 2.730 | 351,164,196 | 351,207,424 |
| PDF extraction, OCR and tokenization | 815 | 8.359 | 351,581,548 | 351,633,408 |
| Replay word counts into segments | 4,231 | 55.140 | 833,969,584 | 842,010,624 |
| Compact vocabulary | 4,614 | 47.929 | 1,161,283,416 | 1,173,983,232 |
| Maintenance vacuum in WAL mode | 985 | 8.597 | 2,006,674,280 | 2,035,916,800 |

At the migration peak, the database used 685,096,960 bytes, its rollback journal
686,679,496, an open but unlinked SQLite temporary file 349,906,944 and scratch
files 1,091. Earlier, the write-ahead log (WAL) reached 427,688,992 bytes and
shared memory reached 851,968 bytes. Adding these independent maxima to the
journal would double-count space used at different times.

At the maintenance peak the database still occupied 993,466,368 bytes.
The WAL used 508,653,240, shared memory 1,966,080, the unlinked vacuum file
502,568,960 and OCR plus scratch files 19,632. After vacuum and close, the
database alone occupied **503,437,312 bytes (480.1 MiB)**. Batch, document,
token, form and summed document frequency counts matched the source, including
2,248,987 distinct forms. Peak resident memory reported by `getrusage` was
152.6 MiB for Python and 158.4 MiB for children over the entire run including
setup. These are separate high-water marks, with no simultaneous memory total.

The two extraction checks used the production text reader with generated inputs.
Calibre converted a 48,278-byte MOBI to an EPUB and returned 118,000 characters.
The scratch directory reached 382,756 bytes. A four-page, 200 dpi image-only
PDF (234,051 bytes) triggered OCRmyPDF and Calibre, returned 4,720 characters
and left an 18,541-byte searchable EPUB in the isolated OCR cache. Scratch files
reached 800,108 bytes. Both peaks include the 1,091 bytes of Calibre settings.
These small examples exercise both code paths. Long scans, larger images,
concurrent jobs and accumulated OCR copies can take much more space.

## Reproduce

Run from the repository root in the project environment. Supply a closed,
checkpointed catalog with a single compacted vocabulary segment. The run used
macOS on arm64, Python 3.12.4, SQLite 3.55.0, Calibre 9.14.0, Ghostscript 10.08.1,
`pdftotext`, OCRmyPDF 17.16.0 and Tesseract with English data.

```sh
python -m scripts.benchmark_catalog_space /path/to/catalog.sqlite3
```

- The script copies the source file before opening the copy as immutable and
  read-only. It never opens the live catalog in SQLite or accesses Calibre's
  metadata database. Temporary files are removed on exit. The harness also
  needs room for the input snapshot (503,441,408 bytes here) and generated
  source files outside the measured tree.
- The fixture used the real metadata, summaries and 52,688 passage batches of
  1,426 records. It expanded INT8 batches to float16 to reproduce the old
  4 KiB page layout for size testing only. The original precision is lost.
  Use the original float16 cache for relevance comparisons.
- The script ran the production migration, then exercised the two extraction
  paths serially. It replayed 1,415 documents' existing counts as 89 segments
  of up to 16 documents in ID order. It wrote in vocabulary order with a commit
  every 50,000 posting rows. This avoids re-extracting the entire collection,
  and changes page packing, WAL traffic and timings from a worker backfill.
  The generated examples never enter the vocabulary.
- Each phase sampled at both boundaries and with a 5 ms wait between scans.
  Scans include the database, WAL, shared memory, journal, OCR cache and
  scratch tree, including the redirected `TMPDIR`, `SQLITE_TMPDIR` and
  Calibre temporary and configuration directories. The sampler checks
  `/dev/fd` for the Python process's unlinked regular files, counts each
  device/inode pair once, and ignores symlinks. Logical and allocated
  (`st_blocks × 512`) maxima are computed independently across samples.
  Short-lived files between scans, unlinked files in child processes, files
  outside the tree and filesystem metadata can escape measurement. These
  observed peaks do not guarantee sufficient free space on another machine.
