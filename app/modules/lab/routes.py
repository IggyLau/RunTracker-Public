"""Lab: explore relationships between run metrics and Fitbit health data, live.

  /lab/            the page (all the maths for the chart runs in the browser)
  /lab/data.json   the three tables (runs, minutes, days) it explores
  /lab/warm        (POST) start loading the local language model in the background
  /lab/ask         (POST) {"question": "..."} -> Lab settings picked by the local model
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader

from ...core import config, db
from ...core.auth import require_user
from ..running.routes import base_ctx, build_weeks, run_roles, same_origin
from . import insights, llm, metrics, query

router = APIRouter(prefix="/lab")
here = Path(__file__).parent
templates = Jinja2Templates(directory=str(here / "templates"))
templates.env.loader = ChoiceLoader([FileSystemLoader(str(here / "templates")),
                                     FileSystemLoader(str(here.parent / "running" / "templates"))])


@router.get("/", response_class=HTMLResponse)
def lab_page(request: Request, user: str = Depends(require_user)):
    plan, today, _ = build_weeks()
    return templates.TemplateResponse(request, "lab.html", base_ctx(request, plan, today)
                                      | {"page": "lab", "ask_enabled": llm.enabled()})


@router.get("/data.json")
def lab_data(user: str = Depends(require_user)):
    plan, today, weeks = build_weeks()
    start = min(plan.start.isoformat(), config.RUN_HISTORY_START)
    data = metrics.build(db.runs_with_hr(start), run_roles(weeks), db.health_between(start, date.today().isoformat()))
    data["insights"] = insights.answer(data)
    return JSONResponse(data)


@router.post("/warm", dependencies=[Depends(same_origin)])
def lab_warm(user: str = Depends(require_user)):
    return JSONResponse({"enabled": llm.preload_enabled(), "started": llm.warm()})


_asking = llm.ASK_LOCK  # one question at a time: the model is the costly part
MAX_QUESTION = 300


@router.post("/ask", dependencies=[Depends(same_origin)])
def lab_ask(question: str = Body(..., embed=True), user: str = Depends(require_user)):
    """Turn a plain-English question into Lab settings. Only the question (and the
    metric list) goes to the model on this machine; the page draws the chart itself."""
    q = question.strip()
    if not 3 <= len(q) <= MAX_QUESTION:
        return JSONResponse({"error": f"Ask in 3 to {MAX_QUESTION} characters."}, status_code=400)
    if not llm.enabled():
        return JSONResponse({"error": "Asking isn't set up on this server."}, status_code=503)
    if not _asking.acquire(blocking=False):
        return JSONResponse({"error": "Still answering the last question."}, status_code=429)
    try:
        return JSONResponse(llm.ask(q))
    except query.QueryError:
        return JSONResponse({"error": "Couldn't turn that into a chart. Try naming the two things to compare."},
                            status_code=422)
    except OSError:
        return JSONResponse({"error": "The model isn't answering right now. Try again in a minute."}, status_code=503)
    finally:
        _asking.release()
