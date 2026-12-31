"""T3: the v3 ``GET /residuals`` route.

Without ``?reader_id=`` the facade's signed residual-component history is
returned.  With ``?reader_id=`` the per-reader residual points, the learned
``UnknownPrior`` and the over/under-assignment diagnostic are published.

The route is pure transport: heavy reads are delegated to the facade and never
import ``runtime.fakes``.  It is mounted unconditionally.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from aiohttp import web

from ..facade import FacadeUnavailable
from ..server import CONFIG_KEY, _bounded_float, _facade, _jsonable, _ok, maybe_await

__all__: list[str] = ["register", "residuals_v3"]


def _penalty_scale(request: web.Request) -> float:
    """``WM_UNKNOWN_PENALTY_SCALE`` (DEC-23), default 1.0."""
    from wattmosaic_engine.residual.reader_residual import DEFAULT_PENALTY_SCALE

    raw = request.app.get(CONFIG_KEY, {}).get("wm_unknown_penalty_scale", None)
    if raw is None:
        return DEFAULT_PENALTY_SCALE
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_PENALTY_SCALE
    return value if value >= 0.0 else DEFAULT_PENALTY_SCALE


def _coerce_point(value: Any) -> Any:
    from wattmosaic_engine.contracts import ReaderResidualPoint

    if isinstance(value, ReaderResidualPoint):
        return value
    if isinstance(value, dict):
        return ReaderResidualPoint.model_validate(value)
    return value


#: dev.61 (Round 15 Chloe F1 MINOR): what every point's ``residual_w`` is.
#: On dev.60 the reader-points payload had no top-level ``basis_kind``, so the
#: panel's ``basisText()`` fell back to ``Basis: unknown — no residual model
#: yet`` on all 350/350 rows while the global component-history branch named
#: the basis (``signed_residual``).  Same literal as
#: ``core.diagnostics_api.DiagnosticsApiMixin.RESIDUAL_BASIS_KIND`` and
#: ``api.facade.StubFacade.residual_components``; the route stays pure
#: transport and does not import ``core``.  The per-point ``basis`` field is
#: the stored ``MeasurementBasis`` and stays untouched.
READER_RESIDUAL_BASIS_KIND = "signed_residual"

#: dev.60: the device page asks for its newest ~25 residual points, never the
#: whole reader series (live dev.59: 33,346-35,090 rows / 7.5-8 MB per reader).
READER_POINTS_MAX_LIMIT = 500


def _reader_points_limit(request: web.Request) -> int | None:
    """Parse ``?limit=`` for the per-reader branch (dev.60).

    Soft convention, pinned by the dev.60 contract: a non-numeric, fractional
    or non-finite value falls back to no limit (never 400/500 on this branch),
    and an integer outside 1..500 clamps to the nearest bound.  The
    no-``reader_id`` component-history branch keeps its strict
    ``_bounded_float`` behaviour.
    """
    raw = request.query.get("limit")
    if raw is None or not str(raw).strip():
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        # Non-numeric, fractional or non-finite: no limit (never 400/500 here).
        return None
    return max(1, min(value, READER_POINTS_MAX_LIMIT))


def _accepts_limit_kwarg(method: Any) -> bool:
    """Whether ``reader_residual_points`` accepts ``limit=`` (dev.60).

    Existing stub facades expose only ``reader_residual_points(reader_id)``;
    they must keep working, so the route checks the signature instead of
    calling with the kwarg and catching ``TypeError`` (which could mask a
    genuine error raised inside a facade).
    """
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    return "limit" in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


async def _call_points(method: Any, reader_id: str, limit: int | None) -> Any:
    """Call ``reader_residual_points`` with the bounded kwarg when supported."""
    if limit is None:
        return await maybe_await(method(reader_id))
    if _accepts_limit_kwarg(method):
        return await maybe_await(method(reader_id, limit=limit))
    return await maybe_await(method(reader_id))


async def _component_history(request: web.Request) -> Any:
    """The signed per-component residual history (no reader filter)."""
    hours = _bounded_float(request, "hours", default=24.0, minimum=0.0, maximum=2160.0)
    limit_raw = _bounded_float(request, "limit", default=500.0, minimum=1.0, maximum=5000.0)
    method = getattr(_facade(request), "residual_components", None)
    if method is None:
        raise FacadeUnavailable("residual components are not supported by this backend")
    payload = await asyncio.to_thread(method, hours=hours, limit=int(limit_raw))
    return await maybe_await(payload)


async def residuals_v3(request: web.Request) -> web.Response:
    """Serve ``GET /residuals`` and ``GET /residuals?reader_id=``."""
    reader_id = request.query.get("reader_id")
    if not reader_id:
        return _ok(await _component_history(request))

    from wattmosaic_engine.residual.reader_residual import (
        UnknownPriorModel,
        assignment_diagnostics,
    )

    facade = _facade(request)
    points_method = getattr(facade, "reader_residual_points", None)
    if points_method is None:
        raise FacadeUnavailable("per-reader residuals are not supported by this backend")
    # dev.60: bounded reader points.  ``limit`` slices to the newest N points
    # (still oldest-first) while ``points_total`` and the diagnostics stay over
    # the FULL series.  Without ``limit`` the answer is the full series plus
    # the additive ``points_total`` (and ``limit: null``).
    limit = _reader_points_limit(request)

    # The full-series aggregate info (count + diagnostics) comes from the
    # runtime's SQL aggregates when the facade offers it.  Without that hook
    # the route must see every point once to keep diagnostics/total honest,
    # so it reads unbounded and slices its tail in memory.
    info_method = getattr(facade, "reader_residual_series_info", None)
    info: Any = None
    if callable(info_method):
        info = await maybe_await(info_method(reader_id))
    has_info = isinstance(info, dict) and "points_total" in info

    raw_points = await _call_points(points_method, reader_id, limit if has_info else None)
    all_points = [_coerce_point(p) for p in raw_points]

    if has_info:
        points_total = int(info["points_total"])
        diagnostics_raw = list(info.get("diagnostics") or [])
        points = (
            all_points
            if limit is None
            else (all_points[-limit:] if len(all_points) > limit else all_points)
        )
    else:
        points_total = len(all_points)
        diagnostics_raw = None
        points = all_points if limit is None else all_points[-limit:]

    prior = None
    model = getattr(facade, "residual_model", None)
    if model is not None and callable(getattr(model, "unknown_prior", None)):
        at_fn = getattr(facade, "now", None)
        if not callable(at_fn):
            from wattmosaic_engine.contracts import utcnow

            at_fn = utcnow
        prior = await maybe_await(model.unknown_prior(reader_id, at_fn()))
    if prior is None:
        prior = UnknownPriorModel(penalty_scale=_penalty_scale(request)).initial_prior(reader_id)

    # Diagnostics are always over the full series, never just the slice.
    diagnostics = (
        diagnostics_raw
        if diagnostics_raw is not None
        else assignment_diagnostics(all_points)
    )

    def _diag_json(d: Any) -> dict[str, Any]:
        if isinstance(d, dict):
            return {
                "scope_reader_id": d["scope_reader_id"],
                "day": d["day"],
                "unexplained_share": d["unexplained_share"],
                "subject_share": d["subject_share"],
                "residual_share": d["residual_share"],
            }
        return {
            "scope_reader_id": d.scope_reader_id,
            "day": d.day.isoformat(),
            "unexplained_share": d.unexplained_share,
            "subject_share": d.subject_share,
            "residual_share": d.residual_share,
        }

    payload = {
        "points": [_jsonable(p) for p in points],
        "points_total": points_total,
        # dev.61 (Round 15 Chloe F1): additive top-level label so the device
        # page's residual card names the basis instead of printing "unknown".
        # Applies to every reader-branch response (bounded, full, empty).
        "basis_kind": READER_RESIDUAL_BASIS_KIND,
        "unknown_prior": {
            "scope_reader_id": prior.scope_reader_id,
            "mu_w": prior.mu_w,
            "sigma_w": prior.sigma_w,
            "lambda_u": prior.lambda_u,
            "step_rate_per_h": prior.step_rate_per_h,
        },
        "diagnostics": [_diag_json(d) for d in diagnostics],
    }
    # dev.60: additive ``limit`` — the applied integer when the query asked
    # for one, absent otherwise so the no-limit response stays byte-shaped as
    # before apart from the additive ``points_total``.
    if limit is not None:
        payload["limit"] = limit
    return _ok(payload)


def register(router: web.UrlDispatcher, base: str, deps: object) -> None:
    """Mount ``GET /residuals`` unconditionally."""
    router.add_get(f"{base}/residuals", residuals_v3)
