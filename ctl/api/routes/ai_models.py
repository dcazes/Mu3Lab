"""Local AI models and the household's outside-provider switch (R31)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ctl.ai import local_models, model_runners, voice_reports, voice_settings, voice_tools
from ctl.api import models, runtime
from ctl.api.contracts import ContractRoute
from ctl.api.errors import ApiError
from ctl.api.security import Member, MemberMutation, Operator, OperatorMutation
from ctl.catalog.registry import load
from ctl.chat import chat_ops
from ctl.host.runtime import RuntimePaths
from ctl.tasks.jobs import JobConflict, JobStore

router = APIRouter(prefix="/api/v1/ai", tags=["ai"], route_class=ContractRoute)
NAMESPACE = "ai.models"
ROOT = Path(__file__).resolve().parents[3]


def _view(store: JobStore | None) -> dict:
    paths = RuntimePaths()
    active = next(
        (
            job
            for job in (store.jobs_for_service(local_models.SERVICE_ID, limit=5) if store else [])
            if job.get("state") in {"queued", "running"}
        ),
        None,
    )
    return {
        "ok": True,
        **local_models.status(paths),
        "embedding_locked_by": local_models.index_tied(load().catalog, paths),
        "active_job_id": str(active["id"]) if active else "",
    }


@router.get("/models", response_model=models.AiModels, response_model_exclude_none=True)
def ai_models(_member: Member) -> models.AiModels:
    """Everyone may see where AI requests go; only administrators change it."""
    return models.AiModels.model_validate(_view(JobStore.runtime()))


@router.post("/models/try", response_model=models.AiTryResult, response_model_exclude_none=True)
async def try_model(payload: models.AiTryRequest, operator: OperatorMutation) -> models.AiTryResult:
    """One test answer from a downloaded model or the outside providers, before switching to it."""
    try:
        result = await run_in_threadpool(local_models.try_model, payload.target, payload.prompt)
    except (ValueError, *model_runners.ENGINE_ERRORS) as exc:
        raise ApiError(422, str(exc)) from exc
    return models.AiTryResult.model_validate({"ok": True, **result})


@router.post("/models/{model_id}/remove", response_model=models.OkResponse, response_model_exclude_none=True)
async def remove_model(model_id: str, operator: OperatorMutation) -> models.OkResponse:
    """Delete one downloaded model no setting uses, to free its disk space."""
    if _view(JobStore.runtime())["active_job_id"]:
        raise ApiError(409, "Wait for the AI settings change to finish.")
    try:
        detail = await run_in_threadpool(local_models.remove, model_id)
    except (ValueError, *model_runners.ENGINE_ERRORS) as exc:
        raise ApiError(422, str(exc)) from exc
    return models.OkResponse.model_validate({"ok": True, "message": detail})


@router.put("/models", response_model=models.JobResponse, response_model_exclude_none=True)
def change_ai_models(payload_model: models.AiModelsRequest, request: Request, operator: OperatorMutation):
    """Queue the change: models download and are checked before anything is switched over."""
    store = runtime.job_store()
    paths = RuntimePaths()
    try:
        chosen = local_models.validate(payload_model.model_dump())
    except ValueError as exc:
        raise ApiError(422, str(exc)) from exc
    current = local_models.settings(paths)
    # Compare runners as they take effect: none chosen means the one serving now.
    current["runner"] = local_models.runner(paths).id
    chosen["runner"] = chosen["runner"] or current["runner"]
    if not model_runners.installed(chosen["runner"]):
        raise ApiError(422, "Install that model runner from Apps first.")
    if chosen["embedding_model"] != current["embedding_model"]:
        locked = local_models.index_tied(load().catalog, paths)
        if locked:
            raise ApiError(
                409,
                f"{', '.join(locked)} keeps a search index for one embedding model. "
                "Remove it before changing the search model.",
            )
    if all(chosen[key] == current[key] for key in chosen):
        raise ApiError(422, "These are already the current settings.")
    key = runtime.idempotency_key(request)
    subject = runtime.mutation_subject(operator)
    previous = store.by_idempotency_key(
        key or "",
        kind="wiring",
        service_id=local_models.SERVICE_ID,
        action="apply",
        actor=str(operator["username"]),
        actor_subject=subject,
        namespace=NAMESPACE,
        request=chosen,
    )
    if previous:
        return models.JobResponse.model_validate({"ok": True, "duplicate": True, "job": previous})
    try:
        job = store.create(
            kind="wiring",
            service_id=local_models.SERVICE_ID,
            action="apply",
            actor=str(operator["username"]),
            actor_subject=subject,
            namespace=NAMESPACE,
            request=chosen,
            params=local_models.as_params(chosen),
            detail="Operator changed the AI model settings.",
            idempotency_key=key,
        )
    except JobConflict as conflict:
        raise ApiError(409, "The AI model settings are already being changed.") from conflict
    return models.JobResponse.model_validate({"ok": True, "job": job})


def _voice_apps() -> models.VoiceApps:
    return models.VoiceApps.model_validate(
        {"ok": True, "installed": chat_ops.installed(voice_tools.app().id), "apps": voice_tools.available()}
    )


@router.get("/voice/apps", response_model=models.VoiceApps, response_model_exclude_none=True)
async def voice_apps(_member: Member) -> models.VoiceApps:
    """The app assistants the voice assistant can hand people to."""
    return await run_in_threadpool(_voice_apps)


@router.put("/voice/apps/{app_id}", response_model=models.VoiceApps, response_model_exclude_none=True)
async def change_voice_app(
    app_id: str, payload: models.VoiceAppRequest, operator: OperatorMutation
) -> models.VoiceApps:
    """Switch one app's assistant on or off for voice; the agent sees it from the next call."""
    if app_id not in {item["id"] for item in await run_in_threadpool(voice_tools.available)}:
        raise ApiError(404, "That app has no assistant for the voice assistant to use.")
    voice_tools.set_switch(app_id, payload.on)
    await run_in_threadpool(voice_tools.sync, lambda _line: None)
    return await run_in_threadpool(_voice_apps)


# --- The voice assistant's own settings, voices and speech models ----------------------------


def _voice_page() -> models.VoicePage:
    speech = voice_settings.speech_models()
    store = JobStore.runtime()
    active = next(
        (
            job
            for job in (store.jobs_for_service(speech["app_id"], limit=5) if store else [])
            if job.get("state") in {"queued", "running"}
        ),
        None,
    )
    try:
        search_app_id = voice_settings.search_app().id
    except ValueError:
        search_app_id = ""
    return models.VoicePage.model_validate(
        {
            "ok": True,
            "installed": chat_ops.installed(voice_tools.app().id),
            "settings": voice_settings.get(),
            "speech": speech,
            "voices": voice_settings.voices() if speech["installed"] else [],
            "search_installed": voice_settings.search_installed(),
            "search_app_id": search_app_id,
            "active_job_id": str(active["id"]) if active else "",
        }
    )


@router.get("/voice/settings", response_model=models.VoicePage, response_model_exclude_none=True)
async def voice_page(_member: Member) -> models.VoicePage:
    """Everyone may see how the voice assistant is set up; only administrators change it."""
    return await run_in_threadpool(_voice_page)


@router.put("/voice/settings", response_model=models.VoicePage, response_model_exclude_none=True)
async def change_voice_settings(payload: models.VoiceSettingsRequest, operator: OperatorMutation) -> models.VoicePage:
    """Save responsiveness, interruptions, the voice or web search; the next call uses them, no restart."""
    try:
        await run_in_threadpool(
            voice_settings.save, payload.model_dump(exclude_none=True), operator["username"], lambda _line: None
        )
    except ValueError as exc:
        raise ApiError(422, str(exc)) from exc
    store = JobStore.runtime()
    if store:
        store.record_audit(
            actor=str(operator["username"]),
            event="ai.voice_settings_changed",
            detail="Changed the voice assistant's settings.",
        )
    return await run_in_threadpool(_voice_page)


def _report_audit(operator: Mapping[str, Any], event: str, report_id: str, what: str) -> None:
    store = JobStore.runtime()
    if store:
        store.record_audit(
            actor=str(operator["username"]), event=event, detail=f"{what} voice call report {report_id}."
        )


@router.get("/voice/reports", response_model=models.VoiceReports)
async def voice_reports_list(_operator: Operator) -> models.VoiceReports:
    """The kept call reports, newest first; reports past the household's limit are deleted first."""
    return models.VoiceReports.model_validate({"reports": await run_in_threadpool(voice_reports.listing)})


@router.get("/voice/reports/{report_id}", response_model=models.VoiceReport)
async def voice_report(report_id: str, operator: Operator) -> models.VoiceReport:
    """One call's transcript, tool calls and timing. Each opening is noted in the activity log."""
    try:
        report = await run_in_threadpool(voice_reports.read, report_id)
    except voice_reports.ReportError as exc:
        raise ApiError(404, str(exc), code="report_missing") from None
    _report_audit(operator, "ai.voice_report_opened", report_id, "Opened")
    return models.VoiceReport.model_validate(report)


@router.get("/voice/reports/{report_id}/audio", response_model=models.VoiceReportAudio)
async def voice_report_audio(report_id: str, operator: Operator) -> models.VoiceReportAudio:
    """One call's audio, to play or save. Each listening is noted in the activity log."""
    try:
        audio = await run_in_threadpool(voice_reports.audio, report_id)
    except voice_reports.ReportError as exc:
        raise ApiError(404, str(exc), code="report_missing") from None
    _report_audit(operator, "ai.voice_report_audio", report_id, "Played or saved the audio of")
    return models.VoiceReportAudio(audio=audio)


@router.delete("/voice/reports/{report_id}", response_model=models.VoiceReports)
async def delete_voice_report(report_id: str, operator: OperatorMutation) -> models.VoiceReports:
    """Delete one call's report and audio now."""
    try:
        await run_in_threadpool(voice_reports.delete, report_id)
    except voice_reports.ReportError as exc:
        raise ApiError(404, str(exc), code="report_missing") from None
    _report_audit(operator, "ai.voice_report_deleted", report_id, "Deleted")
    return models.VoiceReports.model_validate({"reports": await run_in_threadpool(voice_reports.listing)})


@router.post("/voice/sample", response_model=models.VoiceSample, response_model_exclude_none=True)
async def voice_sample(payload: models.VoiceSampleRequest, _member: MemberMutation) -> models.VoiceSample:
    """One sentence read aloud in a voice, so people can hear it before choosing it."""
    try:
        audio = await run_in_threadpool(voice_settings.sample, payload.voice)
    except ValueError as exc:
        raise ApiError(422, str(exc)) from exc
    return models.VoiceSample.model_validate({"ok": True, "audio": audio})


@router.get("/voice/apps/check", response_model=models.VoiceToolChecks, response_model_exclude_none=True)
async def check_voice_apps(member: Member) -> models.VoiceToolChecks:
    """Whether each app's tools answer for the person looking, with the keys a call of theirs would use."""
    found = await run_in_threadpool(voice_settings.check_tools, member["email"])
    return models.VoiceToolChecks.model_validate(
        {"ok": True, "apps": [{"id": app_id, **result} for app_id, result in found.items()]}
    )


@router.put("/voice/speech", response_model=models.JobResponse, response_model_exclude_none=True)
def change_speech_models(payload: models.VoiceSpeechRequest, request: Request, operator: OperatorMutation):
    """Choose Speaches' models, which every app using speech shares: set Speaches up again with them.

    Setting up downloads and checks the new models, and points the AI gateway's speech names at them.
    """
    from ctl.catalog import service_config
    from ctl.store.control_state import ControlState

    speech = voice_settings.speech_models()
    if not speech["installed"]:
        raise ApiError(409, "Install Speaches first.")
    chosen = {"stt_model": payload.stt_model, "tts_model": payload.tts_model}
    listed = {part: {option["id"] for option in speech[part]["options"]} for part in ("stt", "tts")}
    if chosen["stt_model"] not in listed["stt"] or chosen["tts_model"] not in listed["tts"]:
        raise ApiError(422, "Choose one of the listed speech models.")
    if chosen == {"stt_model": speech["stt"]["value"], "tts_model": speech["tts"]["value"]}:
        raise ApiError(422, "Speaches already uses these models.")
    store = runtime.job_store()
    service = runtime.service(speech["app_id"])
    key = runtime.idempotency_key(request)
    subject = runtime.mutation_subject(operator)
    previous = store.by_idempotency_key(
        key or "",
        kind="lifecycle",
        service_id=service.id,
        action="retry_setup",
        actor=str(operator["username"]),
        actor_subject=subject,
        namespace="ai.voice_speech",
        request=chosen,
    )
    if previous:
        return models.JobResponse.model_validate({"ok": True, "duplicate": True, "job": previous})
    try:
        service_config.write(service, chosen)
    except (service_config.ConfigurationBusy, ValueError) as exc:
        raise ApiError(409, str(exc)) from exc
    control = ControlState.runtime()
    try:
        job = store.create(
            kind="lifecycle",
            service_id=service.id,
            action="retry_setup",
            actor=str(operator["username"]),
            actor_subject=subject,
            namespace="ai.voice_speech",
            request=chosen,
            commit_state=(lambda job_id: control.set_installation(service.id, "queued", job_id=job_id))
            if control
            else None,
            detail=f"Operator changed the speech models; {service.name} is set up again with them.",
            idempotency_key=key,
        )
    except (JobConflict, ValueError) as exc:
        raise ApiError(409, f"{service.name} is busy with another task; try again in a moment.") from exc
    return models.JobResponse.model_validate({"ok": True, "job": job})


@router.post("/voice/speech/remove", response_model=models.OkResponse, response_model_exclude_none=True)
async def remove_speech_model(
    payload: models.SpeechModelRemoveRequest, operator: OperatorMutation
) -> models.OkResponse:
    """Delete one downloaded speech model Speaches is not set up to use, to free its disk space."""
    if (await run_in_threadpool(_voice_page)).active_job_id:
        raise ApiError(409, "Wait for the speech model change to finish.")
    try:
        detail = await run_in_threadpool(voice_settings.remove_speech_model, payload.model, ROOT, lambda _line: None)
    except ValueError as exc:
        raise ApiError(422, str(exc)) from exc
    store = JobStore.runtime()
    if store:
        store.record_audit(actor=str(operator["username"]), event="ai.speech_model_removed", detail=detail)
    return models.OkResponse.model_validate({"ok": True, "message": detail})
