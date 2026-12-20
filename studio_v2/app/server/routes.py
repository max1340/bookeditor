# -*- coding: utf-8 -*-
"""REST-маршруты локального сервера поверх StudioService.

JSON-контракты и имена методов повторяют прежний pywebview RPC
(WebBridge), чтобы замена транспорта не меняла поведение UI.
SSE-маршрут /api/events обрабатывается в app.py.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from app.core import diagnostics as diag
from app.core import diskspace
from app.core import i18n
from app.core import messages as msg_catalog
from app.core.providers import openrouter_endpoints

Handler = Callable[..., dict]


def _service_lang(service: Any) -> str:
    fn = getattr(service, "_lang", None)
    if callable(fn):
        try:
            return i18n.normalize_lang(fn())
        except Exception:
            pass
    return "ru"


def _body_dict(body: Any) -> dict:
    return body if isinstance(body, dict) else {}


# (method, pattern, handler) — handler(service, params, body, query)
ROUTES: list[tuple[str, re.Pattern[str], Handler]] = []


def route(method: str, pattern: str):
    def deco(fn: Handler) -> Handler:
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn

    return deco


@route("GET", r"/api/health")
def _health(service, p, body, q):
    return {"ok": True, "service": "fb2-repair-studio"}


@route("GET", r"/api/state")
def _state(service, p, body, q):
    return service.get_initial_state()


@route("GET", r"/api/events/poll")
def _events_poll(service, p, body, q):
    return {"ok": True, "events": service.poll_events()}


@route("GET", r"/api/library")
def _library(service, p, body, q):
    return service.get_library()


@route("GET", r"/api/updates/state")
def _update_state(service, p, body, q):
    return service.get_update_state()


@route("GET", r"/api/system-info")
def _system_info(service, p, body, q):
    return service.get_system_info()


def _resolve_openrouter_api_key(service) -> str:
    """Ключ OpenRouter из настроек сервиса (providers.openrouter.api_key или api_key)."""
    settings = getattr(service, "_settings", None)
    if isinstance(settings, dict):
        providers = settings.get("providers")
        if isinstance(providers, dict):
            slot = providers.get("openrouter")
            if isinstance(slot, dict):
                key = str(slot.get("api_key") or "").strip()
                if key:
                    return key
        key = str(settings.get("api_key") or "").strip()
        if key:
            return key
    return ""


@route("GET", r"/api/openrouter/endpoints")
def _openrouter_model_endpoints(service, p, body, q):
    lang = _service_lang(service)
    query = q if isinstance(q, dict) else {}
    model = str(query.get("model") or "").strip()
    if not model:
        payload = msg_catalog.user_error("openrouter_bad_model_id", lang=lang)
        payload["message"] = i18n.tr("route.no_model", lang)
        payload["detail"] = "Не указан параметр ?model=author/slug"
        return 400, payload
    refresh_raw = str(query.get("refresh") or "").strip().lower()
    force_refresh = refresh_raw in ("1", "true", "yes", "on")
    try:
        result = openrouter_endpoints.fetch_openrouter_endpoints(
            model,
            api_key=_resolve_openrouter_api_key(service),
            force_refresh=force_refresh,
        )
    except openrouter_endpoints.OpenRouterEndpointsError as exc:
        payload = msg_catalog.user_error(exc.code, lang=lang)
        payload["message"] = exc.message
        payload["hint"] = exc.hint
        payload["detail"] = diag.mask_secrets(exc.detail)
        return exc.status_code, payload
    except Exception as exc:
        return 502, msg_catalog.user_error("request_failed", lang=lang, detail=diag.mask_secrets(f"{type(exc).__name__}: {exc}"))
    payload = {"ok": True}
    payload.update(result)
    return payload


@route("POST", r"/api/settings")
def _save_settings(service, p, body, q):
    b = _body_dict(body)
    return service.save_settings(b.get("patch", b))


@route("POST", r"/api/settings/model-prefs/reset")
def _reset_model_prefs(service, p, body, q):
    b = _body_dict(body)
    return service.reset_model_prefs(str(b.get("provider_id") or ""))


@route("POST", r"/api/providers/(?P<provider_id>[^/]+)/config")
def _provider_config(service, p, body, q):
    b = _body_dict(body)
    return service.save_provider_config(p["provider_id"], b.get("patch", b))


@route("POST", r"/api/providers/(?P<provider_id>[^/]+)/select-model")
def _provider_select(service, p, body, q):
    b = _body_dict(body)
    return service.select_quick_model(p["provider_id"], str(b.get("model") or b.get("model_id") or ""))


@route("POST", r"/api/providers/(?P<provider_id>[^/]+)/models")
def _provider_models(service, p, body, q):
    b = _body_dict(body)
    return service.fetch_provider_models(p["provider_id"], str(b.get("base_url") or ""), str(b.get("api_key") or ""))


@route("POST", r"/api/connection/test")
def _test_connection(service, p, body, q):
    b = _body_dict(body)
    return service.test_connection(
        str(b.get("base_url") or ""),
        str(b.get("api_key") or ""),
        b.get("timeout"),
        str(b.get("provider_id") or ""),
        draft=b.get("draft") is True,
    )


@route("POST", r"/api/dictionary/book")
def _dict_book(service, p, body, q):
    b = _body_dict(body)
    return service.get_book_dictionary(str(b.get("item_id") or ""))


@route("POST", r"/api/book/auto-terms/exclude")
def _exclude_auto_term(service, p, body, q):
    b = _body_dict(body)
    return service.exclude_book_auto_term(
        str(b.get("term") or ""),
        str(b.get("item_id") or ""),
    )


@route("POST", r"/api/dictionary/custom")
def _dict_custom(service, p, body, q):
    b = _body_dict(body)
    return service.save_custom_dictionary(list(b.get("terms") or []))


@route("POST", r"/api/books/add-paths")
def _add_paths(service, p, body, q):
    b = _body_dict(body)
    kwargs: dict[str, Any] = {}
    if b.get("source"):
        kwargs["source"] = str(b.get("source"))
    if b.get("batch_id"):
        kwargs["batch_id"] = str(b.get("batch_id"))
    if isinstance(b.get("precomputed_hashes"), dict):
        kwargs["precomputed_hashes"] = dict(b.get("precomputed_hashes"))
    return service.add_paths(list(b.get("paths") or []), **kwargs)


@route("POST", r"/api/books/pick-files")
def _pick_files(service, p, body, q):
    return service.pick_files()


@route("POST", r"/api/books/pick-folder")
def _pick_folder(service, p, body, q):
    return service.pick_folder()


@route("POST", r"/api/queue/clear")
def _clear_queue(service, p, body, q):
    return service.clear_queue()


@route("POST", r"/api/queue/output-format")
def _queue_output_format(service, p, body, q):
    b = _body_dict(body)
    ids = b.get("ids")
    return service.set_queue_output_format(ids if isinstance(ids, list) else [], b.get("format"))


@route("POST", r"/api/queue/metadata-audit/start")
def _queue_audit_start(service, p, body, q):
    ids = _body_dict(body).get("ids")
    return service.start_queue_metadata_audit(ids if isinstance(ids, list) else None)


@route("GET", r"/api/queue/metadata-audit/status")
def _queue_audit_status(service, p, body, q):
    return service.get_queue_metadata_audit()


@route("POST", r"/api/queue/metadata-audit/apply")
def _queue_audit_apply(service, p, body, q):
    b = _body_dict(body)
    rows = b.get("items")
    return service.apply_queue_metadata_audit(
        rows if isinstance(rows, list) else [], finalize=b.get("finalize") is True,
        save_mode=str(b.get("save_mode") or ""),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/language")
def _item_language(service, p, body, q):
    return service.set_item_language(p["item_id"], _body_dict(body).get("language"))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/output-format")
def _item_output_format(service, p, body, q):
    return service.set_item_output_format(p["item_id"], _body_dict(body).get("format"))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/select")
def _select_item(service, p, body, q):
    return service.select_item(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/remove")
def _remove_item(service, p, body, q):
    return service.remove_item(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/live-xml")
def _live_xml(service, p, body, q):
    b = _body_dict(body)
    return service.live_edit_xml(p["item_id"], str(b.get("editor_xml") or ""))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/metadata")
def _metadata(service, p, body, q):
    b = _body_dict(body)
    return service.apply_metadata(
        p["item_id"],
        str(b.get("title") or ""),
        str(b.get("first_name") or ""),
        str(b.get("last_name") or ""),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edit-paragraph")
def _edit_paragraph(service, p, body, q):
    b = _body_dict(body)
    return service.edit_paragraph(p["item_id"], int(b.get("p_idx") or 0), str(b.get("new_text") or ""))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/preview/refresh")
def _refresh_preview(service, p, body, q):
    return service.refresh_item_preview(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/save")
def _save_item(service, p, body, q):
    b = _body_dict(body)
    editor_xml = b.get("editor_xml")
    extra = {}
    dismiss = str(b.get("metadata_dismiss_token") or "").strip()
    if dismiss:
        # «Сохранить без изменений» из диалога метаданных: больше не спрашивать для этой книги
        extra["dismiss_token"] = dismiss
    return service.save_item_edits(
        p["item_id"],
        None if editor_xml is None else str(editor_xml),
        str(b.get("save_mode") or "sidecar"),
        **extra,
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/retry-save")
def _retry_save_item(service, p, body, q):
    return service.retry_item_save(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/finalize")
def _finalize_item(service, p, body, q):
    b = _body_dict(body)
    return service.finalize_item(
        p["item_id"], str(b.get("pending_action") or ""), str(b.get("save_mode") or ""),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/resolve-pending")
def _resolve_pending(service, p, body, q):
    b = _body_dict(body)
    return service.resolve_pending_edits(p["item_id"], str(b.get("action") or ""))


@route("POST", r"/api/library/resume-review")
def _resume_review(service, p, body, q):
    ids = _body_dict(body).get("entry_ids")
    return service.resume_library_review([x for x in ids if isinstance(x, str) and x] if isinstance(ids, list) else [])


@route("POST", r"/api/library/finalize-all")
def _finalize_all(service, p, body, q):
    b = _body_dict(body)
    mode = str(b.get("save_mode") or "")
    if "item_ids" in b:
        return service.finalize_all_ready(mode, only_ids=set(_batch_ids(b) or []))
    return service.finalize_all_ready(mode)


def _batch_ids(b):
    ids = b.get("item_ids")
    return [str(x) for x in ids] if isinstance(ids, list) else None


@route("POST", r"/api/queue/batch-review/plan")
def _batch_review_plan(service, p, body, q):
    return service.batch_review_plan(_batch_ids(_body_dict(body)))


@route("POST", r"/api/queue/batch-review/run")
def _batch_review_run(service, p, body, q):
    b = _body_dict(body)
    risky = b.get("confirm_risky_ids")
    return service.batch_accept_confident(
        _batch_ids(b), save=bool(b.get("save")),
        confirm_risky_ids=[str(x) for x in risky] if isinstance(risky, list) else None,
        save_mode=str(b.get("save_mode") or ""),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/metadata-proposal")
def _metadata_proposal(service, p, body, q):
    b = _body_dict(body)
    if b.get("force") is True:
        # Плашка паспорта в шапке ревью: окно «Данные книги» при любой настройке
        return service.get_metadata_proposal(p["item_id"], force=True)
    return service.get_metadata_proposal(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/metadata-confirm")
def _metadata_confirm(service, p, body, q):
    b = _body_dict(body)
    raw = b.get("values") if isinstance(b.get("values"), dict) else {}
    # Только то, что ввёл пользователь: четыре поля, остальные ключи отбрасываются
    values = {k: raw.get(k) for k in ("title", "author", "series", "series_no")}
    return service.confirm_metadata_and_save(
        p["item_id"],
        str(b.get("token") or ""),
        values,
        str(b.get("save_mode") or "sidecar"),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/passport")
def _item_passport_update(service, p, body, q):
    b = _body_dict(body)
    raw = b.get("values") if isinstance(b.get("values"), dict) else {}
    values = {k: raw.get(k) for k in ("title", "author", "series", "series_no")}
    return service.update_item_passport(p["item_id"], values)


@route("POST", r"/api/items/(?P<item_id>[^/]+)/revert")
def _revert_item(service, p, body, q):
    return service.revert_item_edits(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/revert-unmappable")
def _revert_unmappable(service, p, body, q):
    return service.revert_unmappable_edits(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/checkpoint/discard")
def _discard_checkpoint(service, p, body, q):
    return service.discard_item_checkpoint(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/open-folder")
def _open_item_folder(service, p, body, q):
    return service.open_item_folder(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/open-file")
def _open_item_file(service, p, body, q):
    return service.open_item_file(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/decision")
def _edit_decision(service, p, body, q):
    b = _body_dict(body)
    return service.set_edit_decision(p["item_id"], str(b.get("edit_id") or ""), str(b.get("decision") or ""))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/bulk")
def _edit_bulk(service, p, body, q):
    b = _body_dict(body)
    return service.set_edits_decision_bulk(p["item_id"], list(b.get("edit_ids") or []), str(b.get("decision") or ""))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/batch")
def _edit_batch(service, p, body, q):
    b = _body_dict(body)
    return service.accept_edits_batch(p["item_id"], list(b.get("edit_ids") or []), str(b.get("decision") or "accepted"))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/category")
def _edit_category(service, p, body, q):
    b = _body_dict(body)
    return service.accept_category(
        p["item_id"],
        str(b.get("category_key") or b.get("category") or ""),
        str(b.get("decision") or "accepted"),
        bool(b.get("pending_only", False)),
    )


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/accept-all")
def _edit_accept_all(service, p, body, q):
    b = _body_dict(body)
    return service.accept_all_pending(p["item_id"], str(b.get("filter_kind") or "all"), str(b.get("query") or ""))


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/review-stream")
def _edit_review_stream(service, p, body, q):
    return service.review_stream_edits(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/accept-confident")
def _edit_accept_confident(service, p, body, q):
    return service.accept_confident_edits(p["item_id"])


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/restore")
def _edit_restore(service, p, body, q):
    b = _body_dict(body)
    prev = b.get("prev_decisions")
    return service.restore_decisions_batch(p["item_id"], prev if isinstance(prev, dict) else None)


@route("POST", r"/api/items/(?P<item_id>[^/]+)/edits/group")
def _edit_group(service, p, body, q):
    b = _body_dict(body)
    return service.set_group_decision(p["item_id"], str(b.get("chapter") or ""), str(b.get("decision") or ""))


@route("POST", r"/api/usage/stats")
def _usage_stats(service, p, body, q):
    return service.get_usage_stats(_body_dict(body))


@route("POST", r"/api/library/metadata-scan/start")
def _meta_scan_start(service, p, body, q):
    b = _body_dict(body)
    ids = b.get("ids")
    return service.start_metadata_scan(ids if isinstance(ids, list) else None)


@route("POST", r"/api/library/metadata-scan/status")
def _meta_scan_status(service, p, body, q):
    return service.get_metadata_scan()


@route("POST", r"/api/library/integrity/start")
def _integrity_start(service, p, body, q):
    b = _body_dict(body)
    ids = b.get("ids")
    return service.start_integrity_check(ids if isinstance(ids, list) else None)


@route("GET", r"/api/library/integrity/status")
def _integrity_status(service, p, body, q):
    return service.get_integrity_check()


@route("POST", r"/api/library/integrity/cleanup")
def _integrity_cleanup(service, p, body, q):
    b = _body_dict(body)
    paths = b.get("paths")
    return service.integrity_cleanup(paths if isinstance(paths, list) else None)


@route("POST", r"/api/library/integrity/reveal")
def _integrity_reveal(service, p, body, q):
    b = _body_dict(body)
    return service.integrity_reveal(str(b.get("path") or ""))


@route("POST", r"/api/library/integrity/cancel")
def _integrity_cancel(service, p, body, q):
    return service.cancel_integrity_check()


@route("GET", r"/api/recovery/status")
def _recovery_status(service, p, body, q):
    return service.recovery_status()


@route("GET", r"/api/recovery/conflicts")
def _recovery_conflicts(service, p, body, q):
    return service.recovery_conflicts()


@route("POST", r"/api/recovery/resolve")
def _recovery_resolve(service, p, body, q):
    b = _body_dict(body)
    return service.recovery_resolve(str(b.get("op_id") or ""), str(b.get("choice") or ""))


@route("POST", r"/api/library/metadata-fix/apply")
def _meta_fix_apply(service, p, body, q):
    b = _body_dict(body)
    ids = b.get("ids")
    overrides = b.get("overrides")
    return service.apply_metadata_fixes(
        ids if isinstance(ids, list) else None,
        overrides=overrides if isinstance(overrides, dict) else None,
    )


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/metadata-fix/dismiss")
def _meta_fix_dismiss(service, p, body, q):
    return service.dismiss_metadata_check(p["entry_id"])


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/metadata-fix/revert")
def _meta_fix_revert(service, p, body, q):
    return service.revert_metadata_fix(p["entry_id"])


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/metadata/edit")
def _meta_edit(service, p, body, q):
    values = _body_dict(body).get("values")
    return service.edit_library_book_metadata(p["entry_id"], values if isinstance(values, dict) else {})


@route("POST", r"/api/library/pick-export-folder")
def _lib_pick_export_folder(service, p, body, q):
    return service.pick_export_folder()


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/export-copy")
def _lib_export_copy(service, p, body, q):
    data = _body_dict(body)
    return service.export_library_copy(p["entry_id"], str(data.get("format") or ""), str(data.get("path") or ""))


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/add-format")
def _lib_add_format(service, p, body, q):
    return service.export_library_copy(p["entry_id"], str(_body_dict(body).get("format") or ""), "", managed=True)


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/convert")
def _lib_convert(service, p, body, q):
    return service.convert_library_entry(p["entry_id"], str(_body_dict(body).get("format") or ""))


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/link-work")
def _lib_link_work(service, p, body, q):
    return service.link_library_works(p["entry_id"], str(_body_dict(body).get("peer_id") or ""))


@route("POST", r"/api/library/pick-dir")
def _lib_pick_dir(service, p, body, q):
    return service.pick_library_dir()


@route("POST", r"/api/library/open-root")
def _lib_open_root(service, p, body, q):
    return service.open_library_root()


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/open")
def _lib_open(service, p, body, q):
    b = _body_dict(body)
    return service.open_from_library(p["entry_id"], bool(b.get("review_only", False)))


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/open-folder")
def _lib_open_folder(service, p, body, q):
    return service.open_library_book_folder(p["entry_id"])


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/open-file")
def _lib_open_file(service, p, body, q):
    return service.open_library_book_file(p["entry_id"])


@route("POST", r"/api/library/(?P<entry_id>[^/]+)/remove")
def _lib_remove(service, p, body, q):
    b = _body_dict(body)
    return service.remove_library_entry(
        p["entry_id"],
        delete_files=bool(b.get("delete_files", False)),
    )


@route("GET", r"/api/library/trash")
def _trash_list(service, p, body, q):
    return service.library_trash()


@route("POST", r"/api/library/trash/(?P<token>[a-f0-9]{32})/(?P<action>restore|discard)")
def _trash_change(service, p, body, q):
    return service.library_trash(p["action"], p["token"])


@route("POST", r"/api/library/clear")
def _lib_clear(service, p, body, q):
    b = _body_dict(body)
    return service.clear_library(delete_files=bool(b.get("delete_files", False)))


@route("POST", r"/api/library/authors/overview")
def _authors_overview(service, p, body, q):
    return service.get_author_overview()


@route("POST", r"/api/library/authors/merge")
def _authors_merge(service, p, body, q):
    b = _body_dict(body)
    return service.merge_authors(b.get("sources"), b.get("into", ""))


@route("POST", r"/api/library/authors/unmerge")
def _authors_unmerge(service, p, body, q):
    return service.unmerge_author(_body_dict(body).get("name", ""))


@route("POST", r"/api/library/authors/dismiss")
def _authors_dismiss(service, p, body, q):
    b = _body_dict(body)
    return service.dismiss_author_suggestion(b.get("a", ""), b.get("b", ""))


@route("POST", r"/api/library/authors/ai-check")
def _authors_ai_check(service, p, body, q):
    return service.start_author_ai_check()


@route("POST", r"/api/processing/cost-estimate")
def _cost_estimate(service, p, body, q):
    b = _body_dict(body)
    return service.get_cost_estimate(b.get("options") or b)


@route("POST", r"/api/processing/preflight")
def _preflight(service, p, body, q):
    b = _body_dict(body)
    return service.preflight_check(b.get("options") or b)


@route("POST", r"/api/processing/start")
def _start_processing(service, p, body, q):
    b = _body_dict(body)
    options = b.get("options") or b
    return service.start_processing(options, bool(b.get("force_lxml", False)))


@route("POST", r"/api/processing/retry-ai")
def _retry_ai(service, p, body, q):
    b = _body_dict(body)
    return service.retry_ai(b.get("options") or b)


@route("POST", r"/api/processing/retry-ai/cancel")
def _retry_ai_cancel(service, p, body, q):
    b = _body_dict(body)
    return service.cancel_retry_ai(b.get("options") or b)


@route("POST", r"/api/processing/retry-ai/later")
def _retry_ai_later(service, p, body, q):
    """Автопродолжение: повторить вычитку позже (после сброса суточного лимита либо ``at_ts``/``delay_sec``)."""
    b = _body_dict(body)
    return service.retry_ai_later(b.get("options") or b)


@route("POST", r"/api/processing/retry-ai/later/cancel")
def _retry_ai_later_cancel(service, p, body, q):
    b = _body_dict(body)
    return service.cancel_retry_ai_later(b.get("options") or b)


@route("POST", r"/api/processing/switch-model-retry")
def _switch_model_retry(service, p, body, q):
    """«Сменить и повторить»: только по явному согласию пользователя (кнопка в подсказке)."""
    b = _body_dict(body)
    return service.switch_model_and_retry(b.get("options") or b)


@route("POST", r"/api/processing/enqueue")
def _enqueue_items(service, p, body, q):
    b = _body_dict(body)
    raw_ids = b.get("item_ids")
    item_ids = list(raw_ids) if isinstance(raw_ids, list) else None
    return service.enqueue_items(item_ids, b.get("source_choices"))


@route("POST", r"/api/processing/stop")
def _stop_processing(service, p, body, q):
    return service.stop_processing()


@route("POST", r"/api/clipboard/read")
def _clipboard_read(service, p, body, q):
    return service.read_clipboard_text()


@route("POST", r"/api/logs/open")
def _logs_open(service, p, body, q):
    return service.open_logs_folder()


@route("POST", r"/api/open-url")
def _open_url(service, p, body, q):
    b = _body_dict(body)
    return service.open_external_url(str(b.get("url") or ""))


@route("POST", r"/api/updates/check")
def _update_check(service, p, body, q):
    b = _body_dict(body)
    return service.check_for_updates(bool(b.get("manual", True)))


@route("POST", r"/api/updates/cancel")
def _update_cancel(service, p, body, q):
    return service.cancel_update_download()


@route("POST", r"/api/updates/download-install")
def _update_download_install(service, p, body, q):
    return service.download_and_install_update()


@route("POST", r"/api/updates/start-download")
def _update_start_download(service, p, body, q):
    return service.start_update_download()


@route("POST", r"/api/updates/install-restart")
def _update_install_restart(service, p, body, q):
    return service.install_update_and_restart()


@route("POST", r"/api/updates/install-on-exit")
def _update_install_on_exit(service, p, body, q):
    b = _body_dict(body)
    return service.set_install_on_exit(bool(b.get("enabled", True)))


@route("GET", r"/api/whats-new")
def _whats_new(service, p, body, q):
    return service.get_whats_new()


@route("POST", r"/api/whats-new/ack")
def _whats_new_ack(service, p, body, q):
    return service.ack_whats_new()


@route("POST", r"/api/updates/open-release")
def _update_open_release(service, p, body, q):
    b = _body_dict(body)
    return service.open_release_page(str(b.get("url") or ""))


def dispatch(service, method: str, path: str, body: Any = None, query: dict | None = None) -> tuple[int, dict]:
    """Выполнить маршрут; вернуть (HTTP-статус, JSON dict)."""
    lang = _service_lang(service)
    method = (method or "").upper()
    for m, pattern, fn in ROUTES:
        if m != method:
            continue
        match = pattern.match(path or "")
        if match:
            try:
                result = fn(service, match.groupdict(), body, query or {})
            except Exception as exc:  # прежний RPC отдавал dict с ok=False
                space = diskspace.exception_payload(exc, None, lang)
                if space is not None:  # реальный ENOSPC / пропавший том: понятное сообщение вместо «внутренней ошибки»
                    return 507 if space["code"] == "no_space" else 503, space
                return 500, msg_catalog.user_error("internal", lang=lang, detail=diag.mask_secrets(f"{type(exc).__name__}: {exc}"))
            if (
                isinstance(result, tuple)
                and len(result) == 2
                and isinstance(result[0], int)
                and isinstance(result[1], dict)
            ):
                return result
            if isinstance(result, dict):
                return 200, result
            return 200, {"ok": True, "result": result}
    return 404, {"ok": False, "message": i18n.tr("route.not_found", lang)}
