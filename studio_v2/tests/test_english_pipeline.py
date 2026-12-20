"""English proofreading across interruption, restart and final file writing."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from lxml import etree

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (1, 0)]

from app.core.languages.base import get_language_profile
from app.core.pipeline.checkpoints import load_proofread_checkpoint
from app.core.pipeline.engine import FB2RepairEngineV2
from test_epub_native import _opf, make_epub


def _book(path, paragraphs):
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    if path.suffix == ".epub":
        html = '<html xmlns="http://www.w3.org/1999/xhtml"><body>{}</body></html>'
        return make_epub(
            path, ch1=html.format(body), ch2=html.format(""),
            opf=_opf("The diary", "Jane Smith").replace(">ru</dc:language>", ">en-US</dc:language>"),
        )
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        '<description><title-info><genre>sf</genre><author><nickname>Jane Smith</nickname></author>'
        '<book-title>The diary</book-title><lang>en-US</lang></title-info>'
        '<document-info><author><nickname>Test</nickname></author><date>2026-01-01</date>'
        '<id>diary</id><version>1.0</version></document-info></description>'
        f'<body><section>{body}</section></body></FictionBook>', encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("fmt,mode", [("fb2", "fb2"), ("epub", "native_epub")])
@pytest.mark.parametrize("change_profile", [False, True])
def test_english_guard_and_resume(tmp_path, monkeypatch, fmt, mode, change_profile):
    paragraphs = [
        f"On page 42 of diary volume {i}, Alice wrote about teh old house near the river."
        for i in range(6)
    ]
    source = _book(tmp_path / f"diary.{fmt}", paragraphs)
    calls = []

    def make_client(engine, *args, **kwargs):
        def create(**request):
            calls.append(request["messages"])
            if len(calls) == 2:
                engine.stop_event.set()
            edits = [
                dict(paragraph_id=i, before=before, after=after, confidence="high",
                     category="typo", reason="Correct typo")
                for i in (0, 1)
                for before, after in (("teh", "the"), ("Alice", "Alicia"), ("42", "43"))
            ]
            if change_profile and len(calls) > 2:
                edits = []
            message = SimpleNamespace(content=json.dumps({"edits": edits}))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create)),
            models=SimpleNamespace(list=lambda: [SimpleNamespace(id="gpt-4o-mini")]),
        )

    monkeypatch.setattr(FB2RepairEngineV2, "make_client", make_client)
    checkpoint_dir = tmp_path / "checkpoints"
    checkpoint_dir.mkdir()
    options = dict(
        output_format=fmt, pipeline_mode=mode, work_dir=tmp_path / "work",
        checkpoint_dir=checkpoint_dir, library_dir=tmp_path / "lib",
        use_ai=True, ai_metadata=False, ai_ocr=False, ai_headings=False,
        ai_proofread=True, model="gpt-4o-mini", api_key="test-key",
        proofread_mode="full", batch_size=2, ai_arbiter_enabled=False,
        verify_review_edits=False,
    )
    stopped = FB2RepairEngineV2().process_file(source, **options)
    assert stopped["status"] == "stopped"
    checkpoint = load_proofread_checkpoint(source, "full", checkpoint_dir)
    assert checkpoint["language_profile"] == "en"
    assert len(calls) == 2
    override = get_language_profile("ru") if change_profile else None
    result = FB2RepairEngineV2(language_profile=override).process_file(source, **options)
    assert result["status"] == "done"
    # Switching profiles must restart all three batches, without restoring EN edits.
    assert len(calls) == (5 if change_profile else 3)
    if not change_profile:
        assert result["guard_rejected"] >= 4
    assert "typo" in calls[0][0]["content"]
    output = Path(result["fixed_path"])
    if fmt == "epub":
        with ZipFile(output) as archive:
            root = etree.fromstring(archive.read("OEBPS/text/ch1.xhtml"))
    else:
        root = etree.parse(str(output))
    actual = root.xpath("//*[local-name()='body']//*[local-name()='p']/text()")
    expected = paragraphs if change_profile else [p.replace("teh", "the") for p in paragraphs]
    assert actual == expected
