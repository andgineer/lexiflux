import asyncio
import builtins
import hashlib
import json
import sys
import types
from pathlib import Path

import allure
import numpy as np
import pytest
from django.urls import reverse

from lexiflux.language.book_chat import tools
from lexiflux.language.book_chat.book_text import WordPos
from lexiflux.language.book_chat.evidence import Evidence
from lexiflux.language.book_chat.meaning import e5_embed, index, runtime
from lexiflux.language.book_chat.meaning.chunks import CHUNKING_VERSION, book_chunks, weight
from lexiflux.language.book_chat.meaning.runtime import (
    REVISION,
    WHEELS,
    E5Model,
    RuntimeEmbedder,
)
from lexiflux.language.book_chat.meaning.runtime import supported as real_supported
from lexiflux.language.book_chat.prompt import turn_prompt
from lexiflux.language.book_chat.scope import resolve_scope
from lexiflux.language.book_chat.tools import ToolContext, read_passage, search_book
from lexiflux.models import Author, Book, BookMeaningIndex, BookPage, Language
from lexiflux.speech import paths, worker
from lexiflux.speech.bounded_process import ProcessResult
from lexiflux.speech.paths import runtime_python
from lexiflux.speech.piper_wheels import WHEEL_HASHES
from lexiflux.speech.voice_download import PinnedFile
from tests.meaning_fakes import HashingEmbedder, hashed_vector
from tests.speech_fakes import run_async
from tests.test_book_chat import (  # noqa: F401 - fixtures
    PAGE_1,
    PAGE_2,
    PAGE_3,
    FakeChatLLMs,
    _body,
    _events,
    _post,
    asking,
    call,
    cutoff,
    fake,
    make_request,
    page,
    reply,
    scope_at_cutoff,
    word_index,
)

pytestmark = [allure.epic("AI articles"), allure.feature("Book chat meaning search")]


FILLER = " ".join(
    f"Day {n} at the harbour was quiet and grey, and the sea moved slowly under the pier."
    for n in range(25)
)


@pytest.fixture
def arthur_book(db_init, user):
    """The porter story with enough text before the limit for several chunks."""
    book = make_book(
        user,
        [f"<p>{FILLER}</p>{PAGE_1}", f"<p>{FILLER}</p>{PAGE_2}", PAGE_3],
        code="the-porter",
    )
    fire = word_index(page(book, 2), "The", 2)
    book.toc = [["Chapter One", 1, 0], ["The Night Shift", 2, 0], ["The Fire", 2, fire]]
    book.save()
    return book


def on_thread(function, *args):
    """Runs code that calls asyncio.run: Playwright keeps a loop running on the main thread."""
    return run_async(asyncio.to_thread(function, *args))


def build(book):
    index.BUILDER.request(book)
    assert index.BUILDER.run_next()


@pytest.fixture
def embedder(monkeypatch):
    shared = HashingEmbedder()
    monkeypatch.setattr(index, "embedder_factory", lambda: shared)
    return shared


def sentence(number, chars):
    """A sentence of exactly `chars` characters ending with a period."""
    body = f"Sentence{number:03d}"
    while len(body) < chars - 5:
        body += " w" + "x" * min(6, max(chars - 5 - len(body) - 2, 0))
    body = body[: chars - 5].rstrip()
    return (body + " " + "e" * (chars - len(body) - 2) + ".")[:chars]


def make_book(user, pages, code="meaning-book"):
    book = Book.objects.create(
        title="Meaning",
        author=Author.objects.create(name="Writer"),
        language=Language.objects.get(name="English"),
        code=code,
        owner=user,
    )
    for number, content in enumerate(pages, start=1):
        BookPage.objects.create(book=book, number=number, content=content)
    return book


class TestModelFiles:
    def test_the_model_is_xenovas_int8_export_pinned_by_size_and_sha256(self):
        model = E5Model()
        files = model.pinned_files()
        base = f"https://huggingface.co/Xenova/multilingual-e5-small/resolve/{REVISION}"
        assert REVISION == "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
        assert files == {
            Path("onnx/model_quantized.onnx"): PinnedFile(
                f"{base}/onnx/model_quantized.onnx",
                "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
                118_308_185,
            ),
            Path("sentencepiece.bpe.model"): PinnedFile(
                f"{base}/sentencepiece.bpe.model",
                "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
                5_069_051,
            ),
        }

    def test_it_is_downloaded_once_into_a_temporary_folder_verified_then_moved(self, tmp_path):
        manifest, contents = small_manifest(tmp_path)
        fetched = []

        def fetch(pinned, destination):
            model_dir = paths.speech_cache_dir() / f"e5-{REVISION}"
            assert not model_dir.exists()
            assert destination.is_relative_to(paths.speech_cache_dir())
            fetched.append(destination.relative_to(destination.parents[1]).as_posix())
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(contents[pinned.url.rsplit(f"{REVISION}/", 1)[1]])

        model = E5Model(manifest=manifest, fetch=fetch)
        assert model.provide() == paths.speech_cache_dir() / f"e5-{REVISION}"
        assert model.provide() == model.directory
        assert len(fetched) == 2
        assert sorted(p.name for p in paths.speech_cache_dir().iterdir()) == [f"e5-{REVISION}"]

    def test_a_failed_or_wrong_download_leaves_nothing(self, tmp_path):
        manifest, _contents = small_manifest(tmp_path)

        def wrong(_pinned, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"tampered")

        with pytest.raises(RuntimeError, match="failed verification") as failure:
            E5Model(manifest=manifest, fetch=wrong).provide()
        assert "remove" not in str(failure.value).lower()
        assert list(paths.speech_cache_dir().iterdir()) == []

    @pytest.mark.parametrize("damage", ["same size", "truncated", "extra file", "symlink"])
    def test_an_own_folder_failing_verification_is_downloaded_again(self, tmp_path, damage):
        manifest, contents = small_manifest(tmp_path)
        fetched = []

        def fetch(pinned, destination):
            fetched.append(destination.name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(contents[pinned.url.rsplit(f"{REVISION}/", 1)[1]])

        model = E5Model(manifest=manifest, fetch=fetch)
        model.provide()
        tokenizer = model.directory / "sentencepiece.bpe.model"
        if damage == "same size":
            tokenizer.write_bytes(b"x" * len(contents["sentencepiece.bpe.model"]))
        elif damage == "truncated":
            tokenizer.write_bytes(b"pie")
        elif damage == "extra file":
            (model.directory / "stray.bin").write_bytes(b"stray")
        else:
            outside = tmp_path / "outside.model"
            tokenizer.rename(outside)
            tokenizer.symlink_to(outside)
        fetched.clear()
        assert model.present() is None

        assert model.provide() == model.directory

        assert sorted(fetched) == ["model_quantized.onnx", "sentencepiece.bpe.model"]
        assert model.present() == model.directory
        assert sorted(p.name for p in model.directory.rglob("*") if p.is_file()) == [
            "model_quantized.onnx",
            "sentencepiece.bpe.model",
        ]

    def test_the_default_download_is_refused_in_tests(self):
        with pytest.raises(RuntimeError, match="a test reached the network"):
            E5Model().provide()


def small_manifest(tmp_path):
    contents = {"onnx/model_quantized.onnx": b"weights", "sentencepiece.bpe.model": b"pieces"}
    manifest = tmp_path / "e5.json"
    manifest.write_text(
        json.dumps(
            {
                name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in contents.items()
            },
        ),
        encoding="utf-8",
    )
    return manifest, contents


class InstallRecorder:
    def __init__(self):
        self.calls = []
        self.requirements = ""

    async def __call__(self, program, arguments, cwd, timeout):
        self.calls.append((Path(program), list(arguments), Path(cwd)))
        if "--requirement" in arguments:
            self.requirements = Path(arguments[arguments.index("--requirement") + 1]).read_text(
                encoding="utf-8",
            )
        if arguments[2] == "venv":
            python = runtime_python(Path(arguments[3]))
            python.parent.mkdir(parents=True)
            python.write_text("", encoding="utf-8")
        return ProcessResult(0, b"", b"")


def provided_embedder(tmp_path):
    manifest, contents = small_manifest(tmp_path)

    def fetch(pinned, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(contents[pinned.url.rsplit(f"{REVISION}/", 1)[1]])

    recorder = InstallRecorder()
    subject = RuntimeEmbedder(model=E5Model(manifest=manifest, fetch=fetch), install_step=recorder)
    return subject, recorder


class TestRuntime:
    def test_the_runtime_is_the_private_python_with_the_pinned_wheels(self, tmp_path):
        subject, recorder = provided_embedder(tmp_path)
        downloads = []

        on_thread(subject.prepare, lambda: downloads.append(1))

        (venv, venv_args, _), (python, install_args, _), (_, check_args, _) = recorder.calls
        assert venv == tmp_path / "speech-python" / "bin" / "python3.13"
        assert venv_args[:3] == ["-I", "-m", "venv"]
        assert python == runtime_python(Path(venv_args[3]))
        assert {"--require-hashes", "--only-binary=:all:", "--no-deps", "--no-cache-dir"} <= set(
            install_args,
        )
        assert install_args[install_args.index("--index-url") + 1] == "https://pypi.org/simple/"
        lines = recorder.requirements.splitlines()
        assert [line.split()[0] for line in lines] == [
            "onnxruntime==1.31.0",
            "numpy==2.5.4",
            "flatbuffers==25.12.19",
            "packaging==25.0",
            "protobuf==7.36.2",
            "sentencepiece==0.2.3",
        ]
        for name, digests in WHEELS.items():
            if name in WHEEL_HASHES:
                assert digests == WHEEL_HASHES[name]
        assert WHEELS["sentencepiece==0.2.3"] == (
            "80fe42d6ecd3860ee43327de31687f222af8e93f7d66e248d241cf9a0466eb73",
            "dfc31f9f133a2712d396efa94d666c2ad83d5611ce34f11339429c6831253014",
            "4d82f2a0f704f5d0cf027bc8cc5ad49e23c11a9cc0b5bd08ca51985917963bf5",
            "84e9def430ca8cc848b84adb304ffb77bff151cfc7dc66eb881f0385258f536b",
        )
        assert check_args[-1] == "check"
        assert downloads == [1]

    def test_everything_lives_in_the_speech_folder(self, tmp_path):
        subject, _recorder = provided_embedder(tmp_path)
        home = paths.SPEECH_HOME
        before = {path for path in tmp_path.iterdir() if path != home}

        on_thread(subject.prepare, lambda: None)

        assert runtime_python(subject.runtime).is_file()
        assert subject.runtime.is_relative_to(home / "data")
        assert subject.model.directory.is_relative_to(home / "cache")
        assert {path for path in tmp_path.iterdir() if path != home} == before

    def test_an_installed_runtime_and_model_are_not_downloaded_again(self, tmp_path):
        subject, recorder = provided_embedder(tmp_path)
        on_thread(subject.prepare, lambda: None)
        recorder.calls.clear()
        downloads = []

        on_thread(subject.prepare, lambda: downloads.append(1))

        assert recorder.calls == []
        assert downloads == []

    def test_a_missing_runtime_alone_also_shows_the_download_line(self, tmp_path):
        subject, recorder = provided_embedder(tmp_path)
        on_thread(subject.model.provide)
        downloads = []

        on_thread(subject.prepare, lambda: downloads.append(1))

        assert downloads == [1]
        assert recorder.calls

    def test_a_damaged_model_is_downloaded_again_by_the_next_build(self, tmp_path):
        subject, _recorder = provided_embedder(tmp_path)
        on_thread(subject.prepare, lambda: None)
        (subject.model.directory / "sentencepiece.bpe.model").write_bytes(b"broken")
        downloads = []

        on_thread(subject.prepare, lambda: downloads.append(1))

        assert downloads == [1]
        assert subject.model.present() == subject.model.directory

    def test_an_incomplete_runtime_folder_is_installed_again(self, tmp_path):
        subject, recorder = provided_embedder(tmp_path)
        (subject.runtime / "lib").mkdir(parents=True)
        (subject.runtime / "lib" / "half-installed").write_text("x", encoding="utf-8")
        downloads = []

        on_thread(subject.prepare, lambda: downloads.append(1))

        assert downloads == [1]
        assert recorder.calls
        assert runtime_python(subject.runtime).is_file()
        assert not (subject.runtime / "lib" / "half-installed").exists()

    def test_no_meaning_search_error_asks_the_reader_to_remove_anything(self):
        folder = Path(runtime.__file__).parent
        for path in [*folder.glob("*.py"), Path(index.__file__)]:
            assert "remove" not in path.read_text(encoding="utf-8").lower(), path

    def test_installed_needs_the_runtime_and_a_verified_model(self, tmp_path):
        subject, _recorder = provided_embedder(tmp_path)
        assert not subject.installed()
        on_thread(subject.prepare, lambda: None)
        assert subject.installed()
        assert subject.installed()

        tokenizer = subject.model.directory / "sentencepiece.bpe.model"
        tokenizer.write_bytes(b"x" * tokenizer.stat().st_size)
        assert not subject.installed()
        on_thread(subject.prepare, lambda: None)
        assert subject.installed()

        runtime_python(subject.runtime).unlink()
        assert not subject.installed()

    def test_lexiflux_itself_does_not_install_the_runtime_packages(self):
        root = Path(__file__).parents[1]
        files = [*root.glob("requirements*.txt"), *root.glob("requirements*.in")]
        assert files
        for path in files:
            text = path.read_text(encoding="utf-8").lower()
            assert "onnxruntime" not in text
            assert "sentencepiece" not in text

    def test_each_call_is_its_own_bounded_program_at_low_priority(self, tmp_path, monkeypatch):
        subject, _recorder = provided_embedder(tmp_path)
        on_thread(subject.prepare, lambda: None)
        runs = []

        async def fake_run(program, arguments, **kwargs):
            texts = json.loads(Path(arguments[-1]).read_text(encoding="utf-8"))
            runs.append((Path(program), arguments, kwargs, texts))
            vectors = np.stack([hashed_vector(text) for text in texts])
            return ProcessResult(0, vectors.astype(np.float32).tobytes(), b"")

        monkeypatch.setattr(runtime, "run_bounded", fake_run)

        first = on_thread(subject.embed, ["passage: one", "passage: two"], 300.0)
        on_thread(subject.embed, ["query: three"], 12.5)

        assert first.shape == (2, 384)
        assert len(runs) == 2
        program, arguments, options, texts = runs[0]
        assert program == runtime_python(subject.runtime)
        assert arguments[:2] == ["-I", str(Path(e5_embed.__file__))]
        assert texts == ["passage: one", "passage: two"]
        assert options["timeout"] == 300.0
        assert runs[1][2]["timeout"] == 12.5
        environment = options["environment"]
        assert environment["OMP_NUM_THREADS"] == "2"
        assert "HOME" not in environment
        assert Path(environment["TMPDIR"]).is_relative_to(paths.SPEECH_HOME)
        assert Path(options["cwd"]).is_relative_to(paths.SPEECH_HOME)
        assert not list((paths.SPEECH_HOME / "tmp").iterdir())

    def test_a_failed_or_slow_run_is_an_error(self, tmp_path, monkeypatch):
        subject, _recorder = provided_embedder(tmp_path)
        on_thread(subject.prepare, lambda: None)

        async def failing(*_args, **_kwargs):
            return ProcessResult(1, b"", b"Traceback: no model")

        monkeypatch.setattr(runtime, "run_bounded", failing)
        with pytest.raises(runtime.MeaningRuntimeError, match="no model"):
            on_thread(subject.embed, ["query: x"], 5)

        async def slow(*_args, **_kwargs):
            raise TimeoutError

        monkeypatch.setattr(runtime, "run_bounded", slow)
        with pytest.raises(TimeoutError):
            on_thread(subject.embed, ["query: x"], 5)

    def test_a_query_never_downloads(self, tmp_path):
        subject, recorder = provided_embedder(tmp_path)
        with pytest.raises(runtime.MeaningRuntimeError, match="not installed"):
            on_thread(subject.embed, ["query: x"], 5)
        assert recorder.calls == []
        assert not subject.model.directory.exists()

    def test_the_guard_refuses_the_real_runtime_outside_the_test_folder(self, tmp_path):
        subject = RuntimeEmbedder(runtime=Path(sys.prefix))
        model = tmp_path / "model"
        with pytest.raises(RuntimeError, match="use a program inside tmp_path"):
            run_async(subject._run(runtime_python(Path(sys.prefix)), model, ["query: x"], 5))


class TestPlatforms:
    @pytest.mark.parametrize("platform_ok", [True, False])
    def test_meaning_search_exists_where_the_speech_wheels_exist(self, monkeypatch, platform_ok):
        monkeypatch.setattr(worker, "supported_platform", lambda: platform_ok)
        assert real_supported() is platform_ok

    @pytest.mark.parametrize(
        ("system", "machine", "macos", "libc", "expected"),
        [
            ("darwin", "arm64", "14.0", "", True),
            ("darwin", "arm64", "13.6", "", False),
            ("darwin", "x86_64", "14.0", "", False),
            ("linux", "x86_64", "", "glibc", True),
            ("linux", "aarch64", "", "glibc", True),
            ("linux", "x86_64", "", "musl", False),
            ("win32", "AMD64", "", "", True),
            ("win32", "ARM64", "", "", False),
        ],
    )
    def test_the_platforms(self, system, machine, macos, libc, expected):
        assert worker.platform_supported(system, machine, macos, libc) is expected

    def test_elsewhere_search_book_is_never_offered_nor_built(
        self, client, arthur_book, asking, monkeypatch
    ):
        build(arthur_book)
        monkeypatch.setattr(runtime, "supported", lambda: False)
        BookMeaningIndex.objects.all().delete()
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        _events(_post(client, _body(arthur_book)))

        names = [spec["function"]["name"] for spec in asking["llms"].calls[0]["tools"]]
        assert "search_book" not in names
        assert not index.BUILDER.run_next()
        status = client.get(reverse("meaning_search_status"), {"book-code": arthur_book.code})
        assert status.json()["state"] == "unavailable"

    def test_elsewhere_an_existing_index_is_not_offered(
        self, client, arthur_book, asking, monkeypatch
    ):
        build(arthur_book)
        monkeypatch.setattr(runtime, "supported", lambda: False)
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        _events(_post(client, _body(arthur_book)))

        names = [spec["function"]["name"] for spec in asking["llms"].calls[0]["tools"]]
        assert "search_book" not in names


class FakeOrt(types.SimpleNamespace):
    pass


def fake_runtime_modules(monkeypatch, order):
    class Options:
        pass

    class Input:
        def __init__(self, name):
            self.name = name

    class Session:
        last = None

        def __init__(self, path, sess_options, providers):
            order.append("session")
            self.path = path
            self.options = sess_options
            self.providers = providers
            self.feeds = None
            Session.last = self

        def get_inputs(self):
            return [Input("input_ids"), Input("attention_mask"), Input("token_type_ids")]

        def run(self, _names, feeds):
            self.feeds = feeds
            ids = feeds["input_ids"].astype(np.float32)
            # A token's vector: its id, then ones; padding rows get a huge value.
            hidden = np.ones((*ids.shape, 384), dtype=np.float32)
            hidden[..., 0] = ids
            hidden[feeds["attention_mask"] == 0] = 1000.0
            return [hidden]

    onnxruntime = FakeOrt(
        SessionOptions=Options,
        InferenceSession=Session,
        ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL="sequential"),
    )

    class Processor:
        def __init__(self, model_file):
            self.model_file = model_file

        def encode(self, text):
            return [len(word) for word in text.split()]

    sentencepiece = types.SimpleNamespace(SentencePieceProcessor=Processor)
    monkeypatch.setitem(sys.modules, "onnxruntime", onnxruntime)
    monkeypatch.setitem(sys.modules, "sentencepiece", sentencepiece)
    return Session


class TestRuntimeScript:
    def test_two_threads_lowest_priority_then_the_model(self, tmp_path, monkeypatch, capsysbinary):
        order = []
        monkeypatch.setattr(e5_embed.os, "nice", lambda value: order.append(("nice", value)))
        real_import = builtins.__import__

        def tracking_import(name, *args, **kwargs):
            if name == "onnxruntime":
                order.append("import onnxruntime")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", tracking_import)
        session = fake_runtime_modules(monkeypatch, order)
        texts = tmp_path / "texts.json"
        texts.write_text(json.dumps(["passage: a bb", "query: ccc"]), encoding="utf-8")

        e5_embed.main([str(tmp_path / "model"), str(texts)])

        assert order[0] == ("nice", 19)
        assert order.index(("nice", 19)) < order.index("import onnxruntime")
        options = session.last.options
        assert options.intra_op_num_threads == 2
        assert options.inter_op_num_threads == 1
        assert session.last.path == str(tmp_path / "model" / "onnx" / "model_quantized.onnx")
        assert session.last.providers == ["CPUExecutionProvider"]
        vectors = np.frombuffer(capsysbinary.readouterr().out, dtype=np.float32).reshape(2, 384)
        assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0)

    def test_on_windows_the_process_gets_the_idle_priority_class(self, monkeypatch):
        import ctypes  # noqa: PLC0415

        calls = []
        kernel32 = types.SimpleNamespace(
            GetCurrentProcess=lambda: "this process",
            SetPriorityClass=lambda process, priority: calls.append((process, priority)),
        )
        monkeypatch.setattr(e5_embed.sys, "platform", "win32")
        monkeypatch.setattr(
            ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False
        )
        monkeypatch.setattr(e5_embed.os, "nice", lambda _value: pytest.fail("nice on Windows"))

        e5_embed.lowest_priority()

        assert calls == [("this process", 0x40)]

    def test_texts_are_cut_at_512_tokens_with_xlmr_specials(self, monkeypatch):
        fake_runtime_modules(monkeypatch, [])
        processor = sys.modules["sentencepiece"].SentencePieceProcessor("m")
        long = " ".join(["word"] * 2_000)

        ids = e5_embed.token_ids(processor, long)

        assert len(ids) == 512
        assert ids[0] == 0
        assert ids[-1] == 2
        assert ids[1] == len("word") + 1
        assert e5_embed.token_ids(processor, "")[:] == [0, 2]

    def test_mean_pooling_over_real_tokens_then_l2_normalization(self, monkeypatch):
        session_class = fake_runtime_modules(monkeypatch, [])
        ort = sys.modules["onnxruntime"]
        session = session_class("m", e5_embed.session_options(ort), ["CPUExecutionProvider"])
        processor = sys.modules["sentencepiece"].SentencePieceProcessor("m")

        vectors = e5_embed.embed(session, processor, ["a", "a bb ccc dddd"])

        # "a": ids 0, 2, 2 -> mean of first dimension 4/3, other dimensions 1; padding ignored.
        expected = np.ones(384, dtype=np.float32)
        expected[0] = (0 + 2 + 2) / 3
        assert np.allclose(vectors[0], expected / np.linalg.norm(expected))
        assert set(session.feeds) == {"input_ids", "attention_mask", "token_type_ids"}
        assert not session.feeds["token_type_ids"].any()


class TestChunks:
    def test_chunks_are_sentences_up_to_1000_characters(self, db_init, user):
        sentences = [sentence(n, 95) for n in range(30)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])

        chunks = book_chunks(book)

        assert all(len(chunk.text) <= 1_000 for chunk in chunks)
        assert chunks[0].text == " ".join(sentences[:10])
        assert chunks[0].first == WordPos(1, 0)
        assert chunks[-1].text.endswith(sentences[-1])

    def test_a_chunk_starts_with_the_last_sentence_of_a_chunk_of_several(self, db_init, user):
        sentences = [sentence(n, 300) for n in range(7)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])

        texts = [chunk.text for chunk in book_chunks(book)]

        assert texts == [
            " ".join(sentences[0:3]),
            " ".join(sentences[2:5]),
            " ".join(sentences[4:7]),
        ]

    def test_no_repeat_after_a_chunk_of_one_sentence(self, db_init, user):
        sentences = [sentence(n, 600) for n in range(3)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])

        assert [chunk.text for chunk in book_chunks(book)] == sentences

    def test_a_longer_sentence_is_cut_at_word_boundaries_and_not_repeated(self, db_init, user):
        words = [f"w{n:04d}" for n in range(450)]
        long = " ".join(words) + "."
        short = [sentence(n, 100) for n in range(2)]
        book = make_book(user, [f"<p>{long} {short[0]} {short[1]}</p>"])

        chunks = book_chunks(book)

        pieces = chunks[:3]
        assert all(len(piece.text) <= 1_000 for piece in pieces)
        assert " ".join(piece.text for piece in pieces) == long
        assert all(piece.text.split()[0] in words for piece in pieces)
        assert [chunk.text for chunk in chunks[3:]] == [" ".join(short)]

    def test_no_repeat_when_the_repeated_sentence_and_the_next_would_not_fit(self, db_init, user):
        sentences = [*(sentence(n, 300) for n in range(3)), sentence(3, 800), sentence(4, 100)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])

        texts = [chunk.text for chunk in book_chunks(book)]

        assert texts == [" ".join(sentences[0:3]), " ".join(sentences[3:5])]

    def test_a_single_word_over_1000_characters_is_a_chunk_of_its_own(self, db_init, user):
        giant = "北" * 1_200
        book = make_book(user, [f"<p>Before it. {giant} After it.</p>"])

        texts = [chunk.text for chunk in book_chunks(book)]

        assert giant in texts
        assert all(text == giant or giant not in text for text in texts)

    def test_characters_of_scripts_without_spaces_count_as_3(self, db_init, user):
        assert weight("ab 北京") == 3 + 2 * 3
        sentences = [f"A{n} " + "北京" * 50 + "." for n in range(6)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])

        texts = [chunk.text for chunk in book_chunks(book)]

        assert texts[0] == " ".join(sentences[:3])

    def test_a_paragraph_end_ends_a_sentence(self, db_init, user):
        """A dialogue page: short paragraphs without a full stop."""
        lines = [f"— Line {n:02d} of a dialogue without any stop at all" for n in range(60)]
        book = make_book(user, ["".join(f"<p>{line}</p>" for line in lines)])
        plain = [line.removeprefix("— ") for line in lines]

        chunks = book_chunks(book)

        groups = []
        for chunk in chunks:
            members = [line for line in plain if line in chunk.text]
            assert chunk.text == " ".join(members)
            groups.append(members)
        assert len(groups) > 2
        for group, following in zip(groups, groups[1:], strict=False):
            assert following[0] == group[-1]
        assert groups[-1][-1] == plain[-1]

    def test_a_line_break_also_ends_a_sentence(self, db_init, user):
        book = make_book(user, ["<p>first line without a stop<br>second line without one</p>"])
        page_ = BookPage.objects.get(book=book)
        assert len(set(page_.word_sentence_mapping.values())) == 1
        sentences = [
            (first, last)
            for first, last in __import__(
                "lexiflux.language.book_chat.meaning.chunks", fromlist=["_sentences"]
            )._sentences(page_)
        ]
        assert sentences == [(0, 4), (5, 8)]

    def test_indexes_chunked_before_paragraph_ends_count_as_missing(self, arthur_book):
        assert CHUNKING_VERSION == 2
        build(arthur_book)
        BookMeaningIndex.objects.update(chunking_version=1)
        assert not index.has_current_index(arthur_book)

    def test_chunks_may_cross_pages(self, db_init, user):
        book = make_book(user, ["<p>The end of one page.</p>", "<p>The start of the next.</p>"])

        (chunk,) = book_chunks(book)

        assert (chunk.first, chunk.last) == (WordPos(1, 0), WordPos(2, 4))


class TestIndex:
    def test_one_index_per_book_with_revision_chunking_ranges_and_float32_vectors(
        self, arthur_book, embedder
    ):
        build(arthur_book)

        stored = BookMeaningIndex.objects.get(book=arthur_book)
        chunks = book_chunks(arthur_book)
        assert stored.model_revision == REVISION
        assert stored.chunking_version == CHUNKING_VERSION
        assert stored.chunks == [
            [c.first.page, c.first.word, c.last.page, c.last.word] for c in chunks
        ]
        vectors = np.frombuffer(bytes(stored.vectors), dtype=np.float32).reshape(len(chunks), 384)
        assert np.allclose(vectors[0], hashed_vector("passage: " + chunks[0].text))

    def test_each_chunk_is_embedded_as_a_passage(self, arthur_book, embedder):
        build(arthur_book)

        texts = [text for batch, _timeout in embedder.calls for text in batch]
        assert texts == ["passage: " + chunk.text for chunk in book_chunks(arthur_book)]

    def test_it_is_deleted_with_the_book(self, arthur_book):
        build(arthur_book)
        arthur_book.delete()
        assert not BookMeaningIndex.objects.exists()

    def test_it_is_shared_by_every_reader_of_the_book(self, client, arthur_book, asking):
        build(arthur_book)
        other = type(arthur_book.owner).objects.create_user(
            username="other",
            email="other@example.com",
            password="x",
        )
        arthur_book.public = True
        arthur_book.save()
        client.force_login(other)

        status = client.get(reverse("meaning_search_status"), {"book-code": arthur_book.code})

        assert status.json()["state"] == "ready"
        assert BookMeaningIndex.objects.count() == 1

    @pytest.mark.parametrize(
        "changes",
        [{"model_revision": "another"}, {"chunking_version": CHUNKING_VERSION + 1}],
    )
    def test_an_index_of_another_revision_or_chunking_counts_as_missing(
        self, client, arthur_book, asking, changes
    ):
        build(arthur_book)
        BookMeaningIndex.objects.update(**changes)
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        _events(_post(client, _body(arthur_book)))

        names = [spec["function"]["name"] for spec in asking["llms"].calls[0]["tools"]]
        assert "search_book" not in names
        assert index.BUILDER.run_next()
        stored = BookMeaningIndex.objects.get(book=arthur_book)
        assert (stored.model_revision, stored.chunking_version) == (REVISION, CHUNKING_VERSION)

    def test_the_build_starts_with_the_first_question(self, client, arthur_book, asking):
        status = client.get(reverse("meaning_search_status"), {"book-code": arthur_book.code})
        assert status.json()["state"] == "none"
        asking["llms"] = FakeChatLLMs([reply("Ок.")])

        _events(_post(client, _body(arthur_book)))

        status = client.get(reverse("meaning_search_status"), {"book-code": arthur_book.code})
        assert status.json() == {"state": "waiting", "percent": 0, "reason": ""}
        assert index.BUILDER.run_next()
        status = client.get(reverse("meaning_search_status"), {"book-code": arthur_book.code})
        assert status.json()["state"] == "ready"

    def test_a_refused_question_starts_no_build(self, client, arthur_book, asking):
        _post(client, _body(arthur_book, question=""))
        assert not index.BUILDER.run_next()

    def test_one_build_at_a_time_in_order_and_never_twice(
        self, db_init, user, arthur_book, embedder
    ):
        other = make_book(user, ["<p>Another book. It has words.</p>"], code="other-book")
        seen = []

        def embed(texts, timeout, real=embedder.embed):
            seen.append(
                (index.BUILDER.status(arthur_book)["state"], index.BUILDER.status(other)["state"]),
            )
            return real(texts, timeout)

        embedder.embed = embed
        for book in (arthur_book, other, arthur_book, other):
            index.BUILDER.request(book)

        assert index.BUILDER.run_next()
        assert index.BUILDER.run_next()
        assert not index.BUILDER.run_next()
        assert set(seen) == {("preparing", "waiting"), ("ready", "preparing")}
        assert seen[0] == ("preparing", "waiting")

    def test_a_thread_runs_the_builds_one_after_another(self, transactional_db, user, embedder):
        first = make_book(user, ["<p>One book. Words.</p>"], code="first-book")
        second = make_book(user, ["<p>Two book. Words.</p>"], code="second-book")
        builder = index.IndexBuilder()

        builder.request(first)
        builder.request(second)

        assert builder.drain(30)
        assert BookMeaningIndex.objects.count() == 2

    def test_a_build_of_a_book_deleted_meanwhile_is_discarded(self, arthur_book, embedder):
        real = embedder.embed

        def embed_and_delete(texts, timeout):
            Book.objects.filter(pk=arthur_book.pk).delete()
            return real(texts, timeout)

        embedder.embed = embed_and_delete
        build(arthur_book)

        assert not BookMeaningIndex.objects.exists()
        assert index.BUILDER.status(arthur_book)["state"] == "none"

    def test_a_queued_book_deleted_before_its_turn_is_skipped(self, arthur_book, embedder):
        index.BUILDER.request(arthur_book)
        Book.objects.filter(pk=arthur_book.pk).delete()

        assert index.BUILDER.run_next()

        assert embedder.calls == []
        assert not BookMeaningIndex.objects.exists()

    def test_the_state_shows_percent_done_and_the_index_is_saved_only_complete(
        self, db_init, user, embedder
    ):
        sentences = [sentence(n, 500) for n in range(40)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])
        total = len(book_chunks(book))
        assert total > 16
        seen = []
        real = embedder.embed

        def embed(texts, timeout):
            seen.append(index.BUILDER.status(book))
            assert not BookMeaningIndex.objects.exists()
            return real(texts, timeout)

        embedder.embed = embed
        build(book)

        assert [status["state"] for status in seen] == ["preparing"] * len(seen)
        assert [status["percent"] for status in seen] == [
            min(batch * 16, total) * 100 // total for batch in range(len(seen))
        ]
        assert BookMeaningIndex.objects.filter(book=book).exists()

    def test_the_first_build_on_an_installation_says_it_downloads(self, arthur_book, embedder):
        seen = []
        embedder.download = True

        def downloading_seen(texts, timeout, real=embedder.embed):
            seen.append(index.BUILDER.status(arthur_book)["state"])
            return real(texts, timeout)

        prepare = embedder.prepare

        def prepare_seen(downloading):
            prepare(downloading)
            seen.append(index.BUILDER.status(arthur_book)["state"])

        embedder.prepare = prepare_seen
        embedder.embed = downloading_seen
        build(arthur_book)

        assert seen[:2] == ["downloading", "preparing"]

    def test_a_failure_keeps_a_short_reason_and_saves_nothing(self, db_init, user, embedder):
        sentences = [sentence(n, 500) for n in range(40)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])
        embedder.failure = RuntimeError("the runtime crashed " + "x" * 500)
        embedder.fail_at_batch = 1

        build(book)

        status = index.BUILDER.status(book)
        assert status["state"] == "failed"
        assert status["reason"].startswith("the runtime crashed")
        assert len(status["reason"]) <= 151
        assert not BookMeaningIndex.objects.exists()

    def test_a_timeout_is_a_failure(self, arthur_book, embedder):
        embedder.failure = TimeoutError()
        build(arthur_book)
        assert index.BUILDER.status(arthur_book) == {
            "state": "failed",
            "percent": 0,
            "reason": "preparing took too long",
        }

    def test_each_batch_has_a_time_limit(self, arthur_book, embedder):
        build(arthur_book)
        assert all(0 < timeout <= 300 for _texts, timeout in embedder.calls)

    def test_after_a_restart_an_unfinished_build_starts_from_the_beginning(
        self, db_init, user, embedder, monkeypatch
    ):
        sentences = [sentence(n, 500) for n in range(40)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])
        embedder.failure = SystemExit
        embedder.fail_at_batch = 1
        index.BUILDER.request(book)
        with pytest.raises(SystemExit):
            index.BUILDER.run_next()
        assert not BookMeaningIndex.objects.exists()
        restarted = index.IndexBuilder(autostart=False)
        monkeypatch.setattr(index, "BUILDER", restarted)
        embedder.failure = None
        embedder.calls.clear()

        assert restarted.status(book)["state"] == "none"
        build(book)

        texts = [text for batch, _timeout in embedder.calls for text in batch]
        assert texts == ["passage: " + chunk.text for chunk in book_chunks(book)]

    def test_a_failed_build_waits_for_retry(self, client, arthur_book, asking, embedder):
        embedder.failure = RuntimeError("broken")
        asking["llms"] = FakeChatLLMs([reply("Ок."), reply("Ок.")])
        _events(_post(client, _body(arthur_book)))
        index.BUILDER.run_next()

        _events(_post(client, _body(arthur_book)))
        assert not index.BUILDER.run_next()

        embedder.failure = None
        response = client.post(reverse("retry_meaning_search"), {"book-code": arthur_book.code})
        assert response.json()["state"] == "waiting"
        assert index.BUILDER.run_next()
        assert index.BUILDER.status(arthur_book)["state"] == "ready"

    def test_retry_while_waiting_or_preparing_queues_nothing(
        self, client, arthur_book, asking, embedder
    ):
        retry = reverse("retry_meaning_search")
        index.BUILDER.request(arthur_book)
        assert client.post(retry, {"book-code": arthur_book.code}).json()["state"] == "waiting"
        real = embedder.embed

        def retry_while_preparing(texts, timeout):
            client.post(retry, {"book-code": arthur_book.code})
            return real(texts, timeout)

        embedder.embed = retry_while_preparing

        assert index.BUILDER.run_next()
        assert not index.BUILDER.run_next()
        assert index.BUILDER.status(arthur_book)["state"] == "ready"

    def test_a_current_index_without_the_runtime_or_model_installs_them_at_the_next_question(
        self, client, arthur_book, asking, embedder
    ):
        build(arthur_book)
        embedder.calls.clear()
        embedder.present = False
        status_url = reverse("meaning_search_status")
        assert client.get(status_url, {"book-code": arthur_book.code}).json()["state"] == "none"
        asking["llms"] = FakeChatLLMs([reply("Ок."), reply("Ок.")])
        seen = []
        prepare = embedder.prepare

        def prepare_seen(downloading):
            prepare(lambda: (downloading(), seen.append(index.BUILDER.status(arthur_book))))

        embedder.prepare = prepare_seen

        _events(_post(client, _body(arthur_book)))
        assert client.get(status_url, {"book-code": arthur_book.code}).json()["state"] == "waiting"
        assert index.BUILDER.run_next()
        _events(_post(client, _body(arthur_book)))

        before, after = asking["llms"].calls
        assert "search_book" not in [spec["function"]["name"] for spec in before["tools"]]
        assert "search_book" not in before["messages"][0]["content"]
        assert "search_book" in [spec["function"]["name"] for spec in after["tools"]]
        assert [status["state"] for status in seen] == ["downloading"]
        assert embedder.calls == []
        assert client.get(status_url, {"book-code": arthur_book.code}).json()["state"] == "ready"

    def test_a_failed_install_for_a_current_index_waits_for_retry(
        self, client, arthur_book, asking, embedder
    ):
        build(arthur_book)
        embedder.present = False
        embedder.failure = RuntimeError("no network")
        embedder.fail_at_batch = -1
        asking["llms"] = FakeChatLLMs([reply("Ок."), reply("Ок.")])
        _events(_post(client, _body(arthur_book)))
        index.BUILDER.run_next()
        assert index.BUILDER.status(arthur_book)["state"] == "failed"
        _events(_post(client, _body(arthur_book)))
        assert not index.BUILDER.run_next()

        embedder.failure = None
        response = client.post(reverse("retry_meaning_search"), {"book-code": arthur_book.code})

        assert response.json()["state"] == "waiting"
        assert index.BUILDER.run_next()
        assert index.BUILDER.status(arthur_book)["state"] == "ready"

    def test_status_and_retry_check_the_book(self, client, arthur_book, user):
        client.force_login(user)
        missing = client.get(reverse("meaning_search_status"), {"book-code": "nope"})
        assert missing.status_code == 404
        stranger = type(user).objects.create_user(
            username="stranger",
            email="stranger@example.com",
            password="x",
        )
        client.force_login(stranger)
        assert (
            client.get(
                reverse("meaning_search_status"),
                {"book-code": arthur_book.code},
            ).status_code
            == 403
        )
        assert (
            client.post(
                reverse("retry_meaning_search"),
                {"book-code": arthur_book.code},
            ).status_code
            == 403
        )
        assert not index.BUILDER.run_next()


def search(scope, query, ctx=None):
    ctx = ctx or ToolContext(text=scope.text, evidence=Evidence())
    result = search_book(ctx, query)
    ctx.evidence.commit(result)
    return ctx, result


class TestTool:
    def test_offered_and_described_only_with_a_complete_current_index(
        self, client, arthur_book, asking
    ):
        asking["llms"] = FakeChatLLMs([reply("Ок."), reply("Ок.")])
        _events(_post(client, _body(arthur_book)))
        index.BUILDER.run_next()
        _events(_post(client, _body(arthur_book)))

        before, after = asking["llms"].calls
        assert [spec["function"]["name"] for spec in before["tools"]] == [
            "find_text",
            "read_passage",
            "find_book",
        ]
        assert "search_book" not in before["messages"][0]["content"]
        assert [spec["function"]["name"] for spec in after["tools"]] == [
            "find_text",
            "read_passage",
            "search_book",
            "find_book",
        ]
        system = after["messages"][0]["content"]
        assert "search_book finds passages by meaning, in any language" in system
        assert "Try find_text first" in system

    def test_questions_during_a_build_are_answered_with_the_other_tools(
        self, client, arthur_book, asking
    ):
        index.BUILDER.request(arthur_book)
        asking["llms"] = FakeChatLLMs(
            [reply(calls=[call("search_book", query="job")]), reply("Ответ.")],
        )

        events = _events(_post(client, _body(arthur_book)))

        assert [event["event"] for event in events] == ["scope", "answer", "done"]
        result = next(m for m in asking["llms"].calls[1]["messages"] if m["role"] == "tool")
        assert result["content"].startswith("Not run: there is no tool `search_book`")

    def test_a_query_over_300_characters_is_refused_without_a_search(self, arthur_book, embedder):
        build(arthur_book)
        embedder.calls.clear()

        _ctx, result = search(scope_at_cutoff(arthur_book), "x" * 301)

        assert "Not searched" in result.text
        assert embedder.calls == []
        _ctx, result = search(scope_at_cutoff(arthur_book), "x" * 300)
        assert len(embedder.calls) == 1

    def test_the_query_is_embedded_as_a_query_with_at_most_20_seconds(self, arthur_book, embedder):
        build(arthur_book)
        embedder.calls.clear()
        scope = scope_at_cutoff(arthur_book)

        search(scope, "who hired Arthur")
        search(scope, "x", ToolContext(text=scope.text, evidence=Evidence(), remaining=lambda: 7.5))

        assert embedder.calls[0] == (["query: who hired Arthur"], 20.0)
        assert embedder.calls[1][1] == 7.5

    def test_with_no_time_left_it_reports_a_timeout_without_searching(self, arthur_book, embedder):
        build(arthur_book)
        embedder.calls.clear()
        ctx = ToolContext(
            text=scope_at_cutoff(arthur_book).text,
            evidence=Evidence(),
            remaining=lambda: 0,
        )

        result = search_book(ctx, "job")

        assert "timed out" in result.text
        assert embedder.calls == []

    @pytest.mark.parametrize(
        ("failure", "message"),
        [(TimeoutError(), "timed out"), (RuntimeError("crashed"), "failed (crashed)")],
    )
    def test_a_timeout_or_failure_is_reported_and_other_tools_keep_working(
        self, arthur_book, fake, embedder, failure, message
    ):
        build(arthur_book)
        embedder.failure = failure
        fake["llms"] = FakeChatLLMs(
            [
                reply(
                    calls=[
                        call("search_book", "s1", query="job"),
                        call("find_text", "f1", text="job"),
                    ]
                ),
                reply("Ответ."),
            ],
        )
        req = make_request(scope_at_cutoff(arthur_book))
        req = type(req)(**{**req.__dict__, "meaning_search": True})

        events = list(tools_run(req))

        results = {
            m["tool_call_id"]: m["content"]
            for m in fake["llms"].calls[1]["messages"]
            if m["role"] == "tool"
        }
        assert message in results["s1"]
        assert "night porter" in results["f1"]
        assert events[0] == {
            "event": "progress",
            "tool": "search_book",
            "text": 'Searching the book by meaning for "job"…',
        }
        assert events[-1]["event"] == "answer"

    def test_only_chunks_ending_at_or_before_the_limit_are_ranked(self, arthur_book, embedder):
        build(arthur_book)
        scope = scope_at_cutoff(arthur_book)
        limit = scope.text.limit
        stored = index.load_index(arthur_book)
        crossing = [c for c in stored.chunks if c[0] <= limit < c[1]]
        assert crossing, "the test book needs a chunk crossing the limit"

        _ctx, result = search(scope, "zeppelin Quazzlethorpe exploded above the harbour")

        listed = [(hit.hit.first, hit.hit.last) for hit in result.read]
        assert listed
        assert all(last <= limit for _first, last in listed)
        listed_text = result.text.split("\n", 1)[1]
        assert "zeppelin" not in listed_text
        assert "Quazzlethorpe" not in listed_text

    def test_with_no_text_before_the_limit_there_is_nothing_to_search(self, arthur_book, embedder):
        build(arthur_book)
        embedder.calls.clear()
        scope = resolve_scope(arthur_book, 1, (0, 2), None, spoilers=False)

        _ctx, result = search(scope, "job")

        assert "nothing to search" in result.text
        assert embedder.calls == []

    def test_at_most_5_best_first_without_overlaps(self, db_init, user, embedder):
        sentences = [sentence(n, 300) for n in range(30)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])
        build(book)
        scope = resolve_scope(
            book, 1, (0, len(BookPage.objects.get(book=book).words) - 1), None, spoilers=False
        )
        stored = index.load_index(book)

        _ctx, result = search(scope, sentences[10])

        listed = [(entry.hit.first, entry.hit.last) for entry in result.read]
        assert len(listed) == 5
        query = hashed_vector("query: " + sentences[10])
        scores = {
            chunk: float(stored.vectors[row] @ query) for row, chunk in enumerate(stored.chunks)
        }
        assert [scores[chunk] for chunk in listed] == sorted(
            (scores[chunk] for chunk in listed), reverse=True
        )
        for a, (first, last) in enumerate(listed):
            for other_first, other_last in listed[a + 1 :]:
                assert last < other_first or other_last < first
        skipped = [
            chunk
            for chunk in stored.chunks
            if chunk not in listed and scores[chunk] > scores[listed[-1]]
        ]
        assert skipped
        for first, last in skipped:
            assert any(first <= b and a <= last for a, b in listed)
        assert "closest passages by meaning and may be unrelated" in result.text

    def test_a_hit_has_a_shared_id_page_first_word_chapter_and_text_cut_at_a_word_end(
        self, db_init, user, embedder
    ):
        long = " ".join(f"longword{n:03d}" for n in range(120)) + "."
        book = make_book(user, ["<h2>Opening</h2><p>Arthur came. " + long + "</p>"])
        book.toc = [["Opening", 1, 0]]
        book.save()
        build(book)
        words = len(BookPage.objects.get(book=book).words)
        scope = resolve_scope(book, 1, (0, words - 1), None, spoilers=False)
        ctx = ToolContext(text=scope.text, evidence=Evidence())
        ctx.evidence.commit(tools.find_text(ctx, "Arthur"))

        _ctx, result = search(scope, long[:250], ctx)

        assert [entry.hit.id for entry in result.read][0] == "H2"
        hit = result.read[0].hit
        stored = index.load_index(book)
        assert (hit.first, hit.last) in stored.chunks
        assert hit.chapter == "Opening"
        assert len(hit.context) <= 1_000
        assert long.startswith(hit.context) or hit.context in long
        assert hit.context.split()[-1].startswith("longword")
        assert len(hit.context.split()[-1]) == len("longword000")
        assert f'{hit.id} (page 1, word {hit.first.word}, chapter "Opening")' in result.text

    def test_a_chunk_longer_than_1000_characters_is_cut(self, db_init, user, embedder):
        giant = "a" * 1_200
        book = make_book(user, [f"<p>Start here. {giant} end.</p>"])
        build(book)
        words = len(BookPage.objects.get(book=book).words)
        scope = resolve_scope(book, 1, (0, words - 1), None, spoilers=False)

        _ctx, result = search(scope, giant[:100])

        contexts = [entry.hit.context for entry in result.read]
        assert any(context.startswith("a" * 900) for context in contexts)
        assert all(len(context) <= 1_000 for context in contexts)

    def test_the_same_chunk_found_again_keeps_its_id(self, arthur_book, embedder):
        build(arthur_book)
        scope = scope_at_cutoff(arthur_book)
        ctx, first = search(scope, "night porter job")
        _ctx, again = search(scope, "night porter job", ctx)

        assert [e.hit.id for e in again.read] == [e.hit.id for e in first.read]

    def test_the_result_stays_within_6000_characters(self, db_init, user, embedder):
        sentences = [sentence(n, 990) for n in range(12)]
        book = make_book(user, ["<p>" + " ".join(sentences) + "</p>"])
        book.toc = [["A chapter with a very long title " * 12, 1, 0]]
        book.save()
        build(book)
        words = len(BookPage.objects.get(book=book).words)
        scope = resolve_scope(book, 1, (0, words - 1), None, spoilers=False)

        _ctx, result = search(scope, sentences[3][:200])

        assert len(result.text) <= 6_000
        assert 0 < len(result.read) < 6

    def test_read_passage_reads_around_the_chunk_and_jumps_to_its_first_word(
        self, db_init, user, embedder
    ):
        before = " ".join(f"b{n:03d}" for n in range(400)) + "."
        middle = "The harbour master offered Arthur the post of night porter."
        after = " ".join(f"a{n:03d}" for n in range(400)) + "."
        book = make_book(user, [f"<p>{before}</p>", f"<p>{middle}</p>", f"<p>{after}</p>"])
        build(book)
        words = len(BookPage.objects.get(book=book, number=3).words)
        scope = resolve_scope(book, 3, (0, words - 1), None, spoilers=False)
        ctx, result = search(scope, middle)
        hit = next(entry.hit for entry in result.read if middle in entry.hit.context)

        passage = read_passage(ctx, hit.id)
        ctx.evidence.commit(passage)

        text = passage.text
        assert "b150" in text and "b149" not in text
        assert "a249" in text and "a250" not in text
        assert len(text) <= 6_000
        (entry,) = [e for e in ctx.evidence.read if e.hit.id == hit.id]
        assert entry.kind == "passage"
        assert (entry.to_dict()["page"], entry.to_dict()["word"]) == (
            hit.first.page,
            hit.first.word,
        )


def tools_run(req):
    from lexiflux.language.book_chat.chat import ask_book  # noqa: PLC0415

    return ask_book(req, turn_prompt(req))


@pytest.mark.real_e5
@pytest.mark.skipif(
    __import__("os").environ.get("LEXIFLUX_REAL_E5") != "1",
    reason="set LEXIFLUX_REAL_E5=1 to download and run the real E5 model",
)
class TestRealE5:
    """Downloads the runtime and model once into the app's .speech folder."""

    @pytest.fixture(autouse=True)
    def real_folders(self, monkeypatch):
        from django.conf import settings  # noqa: PLC0415

        monkeypatch.setattr(paths, "SPEECH_HOME", Path(settings.BASE_DIR) / ".speech")
        monkeypatch.setattr(index, "embedder_factory", RuntimeEmbedder)
        monkeypatch.setattr(index, "BUILDER", index.IndexBuilder(autostart=False))

    def test_the_model_card_example_ranks_correctly(self):
        embedder = RuntimeEmbedder()
        on_thread(embedder.prepare, lambda: None)
        queries = on_thread(
            embedder.embed,
            ["query: how much protein should a female eat", "query: 南瓜的家常做法"],
            120,
        )
        passages = on_thread(
            embedder.embed,
            [
                "passage: As a general guideline, the CDC's average requirement of protein for"
                " women ages 19 to 70 is 46 grams per day. But, as you can see from this chart,"
                " you'll need to increase that if you're expecting or training for a marathon."
                " Check out the chart below to see how much protein you should be eating each day.",
                "passage: 1.清炒南瓜丝 原料:嫩南瓜半个 调料:葱、盐、白糖、鸡精 做法: 1、南瓜用刀薄薄的削去表面"
                "一层皮,用勺子刮去瓤 2、擦成细丝(没有擦菜板就用刀慢慢切成细丝) 3、锅烧热放油,入葱花煸出香味"
                " 4、入南瓜丝快速翻炒一分钟左右,放盐、一点白糖和鸡精调味出锅",
            ],
            120,
        )
        scores = queries @ passages.T
        assert scores[0, 0] > scores[0, 1]
        assert scores[1, 1] > scores[1, 0]
        assert np.allclose(np.linalg.norm(passages, axis=1), 1.0, atol=1e-3)

    # The index is built on another thread, which cannot read rows of an open test transaction.
    @pytest.mark.django_db(transaction=True)
    def test_the_alice_concert_is_found_for_a_differently_worded_query(self, db_init, user):
        text = (
            Path(__file__).parent / "resources" / "alice_adventure_in_wonderland.txt"
        ).read_text(
            encoding="utf-8",
        )
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        pages = [
            "".join(f"<p>{p}</p>" for p in paragraphs[start : start + 40])
            for start in range(0, len(paragraphs), 40)
        ]
        book = make_book(user, pages, code="alice-real")
        index.BUILDER.request(book)
        assert on_thread(index.BUILDER.run_next)
        assert index.BUILDER.status(book)["state"] == "ready"
        last_page = BookPage.objects.filter(book=book).order_by("-number").first()
        scope = resolve_scope(
            book, last_page.number, (0, len(last_page.words) - 1), None, spoilers=True
        )

        _ctx, result = search(
            scope,
            "the Hatter performed a song for the royal couple and was accused of wasting time",
        )

        assert any("concert" in entry.hit.context for entry in result.read)
