import os
import time
import urllib.parse
from typing import Optional
from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
import requests

app = FastAPI(title="Budżet domowy - frontend")
templates = Jinja2Templates(directory="app/templates")

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8080")

# Metryki zapytań HTTP przychodzących do frontendu
FRONTEND_HTTP_REQUESTS = Counter(
    "frontend_http_requests_total",
    "Łączna liczba zapytań HTTP obsłużonych przez frontend",
    ["method", "route", "status_code"]
)
FRONTEND_HTTP_DURATION = Histogram(
    "frontend_http_request_duration_seconds",
    "Czas obsługi zapytań HTTP na frontendzie w sekundach",
    ["method", "route", "status_code"]
)

# Metryki zapytań wychodzących z frontendu do backendu (przez Nginx / load balancer)
FRONTEND_BACKEND_CALLS = Counter(
    "frontend_backend_calls_total",
    "Łączna liczba wywołań API backendu wykonanych przez frontend",
    ["method", "api_path", "status_code", "outcome"]
)
FRONTEND_BACKEND_DURATION = Histogram(
    "frontend_backend_call_duration_seconds",
    "Czas trwania wywołań backendu z poziomu frontendu w sekundach",
    ["method", "api_path"]
)


def normalize_route(request: Request) -> str:
    route = request.scope.get("route")
    if route is not None and getattr(route, "path", None):
        return route.path
    return request.url.path


def backend_request(
    method: str,
    api_path: str,
    timeout: float = 3.0,
    json_payload: Optional[dict] = None,
    headers: Optional[dict] = None
) -> requests.Response:
    url = f"{BACKEND_URL.rstrip('/')}{api_path}"
    start = time.perf_counter()
    try:
        resp = requests.request(
            method=method.upper(),
            url=url,
            timeout=timeout,
            json=json_payload,
            headers=headers
        )
        outcome = "ok" if 200 <= resp.status_code < 400 else "http_error"
        FRONTEND_BACKEND_CALLS.labels(
            method=method.upper(),
            api_path=api_path,
            status_code=str(resp.status_code),
            outcome=outcome
        ).inc()
        return resp
    except Exception:
        FRONTEND_BACKEND_CALLS.labels(
            method=method.upper(),
            api_path=api_path,
            status_code="0",
            outcome="network_error"
        ).inc()
        raise
    finally:
        elapsed = time.perf_counter() - start
        FRONTEND_BACKEND_DURATION.labels(
            method=method.upper(),
            api_path=api_path
        ).observe(elapsed)


@app.middleware("http")
async def frontend_metrics_middleware(request: Request, call_next):
    route_path = normalize_route(request)
    method = request.method
    start = time.perf_counter()
    status_code = "500"
    try:
        response = await call_next(request)
        status_code = str(response.status_code)
        return response
    except Exception:
        status_code = "500"
        raise
    finally:
        elapsed = time.perf_counter() - start
        if route_path != "/metrics":
            FRONTEND_HTTP_REQUESTS.labels(
                method=method,
                route=route_path,
                status_code=status_code
            ).inc()
            FRONTEND_HTTP_DURATION.labels(
                method=method,
                route=route_path,
                status_code=status_code
            ).observe(elapsed)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/", response_class=HTMLResponse)
def read_index(request: Request, msg: str = None, err: str = None):
    data = {}
    categories = []
    error = err
    try:
        resp = backend_request("GET", "/api/budget/summary", timeout=3)
        c_resp = backend_request("GET", "/api/categories", timeout=3)

        if resp.status_code == 200 and c_resp.status_code == 200:
            data = resp.json()
            categories = c_resp.json()
        else:
            error = f"Backend zwrócił błąd ({resp.status_code})"
    except Exception as e:
        error = f"Brak połączenia z backendem: {str(e)}"

    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "budget": data,
            "categories": categories,
            "error": error,
            "msg": msg
        }
    )


@app.get("/kategorie", response_class=HTMLResponse)
def read_categories(request: Request, msg: str = None, err: str = None):
    categories_data = []
    transactions = []
    archived_transactions = []
    error = err
    try:
        resp = backend_request("GET", "/api/categories", timeout=3)
        t_resp = backend_request("GET", "/api/transactions", timeout=3)
        a_resp = backend_request("GET", "/api/transactions/archived", timeout=3)

        if resp.status_code == 200 and t_resp.status_code == 200:
            categories_data = resp.json()
            transactions = t_resp.json()
            archived_transactions = a_resp.json() if a_resp.status_code == 200 else []
        else:
            error = f"Backend zwrócił kod: {resp.status_code}"
    except Exception as e:
        error = f"Brak połączenia z backendem: {str(e)}"

    return templates.TemplateResponse(
        "categories.html",
        {
            "request": request,
            "categories": categories_data,
            "transactions": transactions,
            "archived_transactions": archived_transactions,
            "error": error,
            "msg": msg
        }
    )


@app.get("/transactions/{transaction_id}/edit", response_class=HTMLResponse)
def edit_transaction_page(request: Request, transaction_id: int, err: str = None):
    transaction = None
    categories = []
    error = err
    try:
        t_resp = backend_request("GET", f"/api/transactions/{transaction_id}", timeout=3)
        c_resp = backend_request("GET", "/api/categories", timeout=3)
        if t_resp.status_code == 200 and c_resp.status_code == 200:
            transaction = t_resp.json()
            categories = c_resp.json()
        else:
            error = f"Nie znaleziono transakcji o ID {transaction_id}"
    except Exception as e:
        error = f"Błąd połączenia z backendem: {str(e)}"

    return templates.TemplateResponse(
        "edit_transaction.html",
        {
            "request": request,
            "transaction": transaction,
            "categories": categories,
            "error": error
        }
    )


@app.post("/transactions/edit/{transaction_id}")
async def update_transaction_submit(transaction_id: int, request: Request):
    body = (await request.body()).decode("utf-8")
    form_data = urllib.parse.parse_qs(body)

    title = form_data.get("title", [""])[0]
    amount_str = form_data.get("amount", ["0"])[0]
    category_id_str = form_data.get("category_id", ["1"])[0]
    changed_by = form_data.get("changed_by", ["Użytkownik"])[0]

    try:
        payload = {
            "title": title,
            "amount": float(amount_str),
            "category_id": int(category_id_str),
            "changed_by": changed_by
        }
        resp = backend_request(
            "PUT",
            f"/api/transactions/{transaction_id}",
            json_payload=payload,
            headers={"X-User": changed_by},
            timeout=3
        )
        if resp.status_code == 200:
            return RedirectResponse(url="/kategorie?msg=Zaktualizowano+transakcje+i+zapisano+historie", status_code=303)
        detail = resp.json().get("detail", "Błąd walidacji")
        return RedirectResponse(
            url=f"/transactions/{transaction_id}/edit?err={urllib.parse.quote(str(detail))}",
            status_code=303
        )
    except Exception as e:
        return RedirectResponse(
            url=f"/transactions/{transaction_id}/edit?err={urllib.parse.quote(str(e))}",
            status_code=303
        )


@app.get("/transactions/{transaction_id}/history", response_class=HTMLResponse)
def transaction_history_page(request: Request, transaction_id: int):
    history = []
    error = None
    try:
        resp = backend_request("GET", f"/api/transactions/{transaction_id}/history", timeout=3)
        if resp.status_code == 200:
            history = resp.json()
        else:
            error = resp.json().get("detail", f"Błąd pobierania historii ({resp.status_code})")
    except Exception as e:
        error = f"Błąd połączenia z backendem: {str(e)}"

    return templates.TemplateResponse(
        "history.html",
        {
            "request": request,
            "transaction_id": transaction_id,
            "history": history,
            "error": error
        }
    )


@app.get("/alerts", response_class=HTMLResponse)
def alerts_page(request: Request):
    error = None
    try:
        response = backend_request("GET", "/api/alerts", timeout=5)
        alerts = response.json() if response.status_code == 200 else []
        if response.status_code != 200:
            error = f"Błąd API alertów: {response.status_code}"
    except Exception as e:
        alerts = []
        error = f"Błąd połączenia z backendem: {e}"

    return templates.TemplateResponse(
        "alerts.html",
        {"request": request, "alerts": alerts, "error": error}
    )


@app.post("/transactions/add")
async def add_transaction(request: Request):
    body = (await request.body()).decode("utf-8")
    form_data = urllib.parse.parse_qs(body)

    title = form_data.get("title", [""])[0]
    amount_str = form_data.get("amount", ["0"])[0]
    category_id_str = form_data.get("category_id", ["1"])[0]
    changed_by = form_data.get("changed_by", ["Użytkownik"])[0]

    try:
        payload = {
            "title": title,
            "amount": float(amount_str),
            "category_id": int(category_id_str),
            "changed_by": changed_by
        }
        resp = backend_request(
            "POST",
            "/api/transactions",
            json_payload=payload,
            headers={"X-User": changed_by},
            timeout=3
        )
        if resp.status_code == 201:
            return RedirectResponse(url="/?msg=Dodano+nowa+transakcje", status_code=303)
        detail = resp.json().get("detail", "Błąd walidacji")
        return RedirectResponse(url=f"/?err={urllib.parse.quote(str(detail))}", status_code=303)
    except Exception as e:
        return RedirectResponse(url=f"/?err={urllib.parse.quote(str(e))}", status_code=303)


@app.post("/transactions/delete/{transaction_id}")
async def delete_transaction(transaction_id: int, request: Request):
    body = (await request.body()).decode("utf-8")
    form_data = urllib.parse.parse_qs(body)
    changed_by = form_data.get("changed_by", ["Użytkownik"])[0]

    try:
        resp = backend_request(
            "DELETE",
            f"/api/transactions/{transaction_id}",
            headers={"X-User": changed_by},
            timeout=3
        )
        if resp.status_code == 200:
            return RedirectResponse(
                url="/kategorie?msg=Przeniesiono+transakcje+do+archiwum+i+zapisano+historie",
                status_code=303
            )
    except Exception:
        pass
    return RedirectResponse(url="/kategorie?err=Nie+udalo+sie+usunac+transakcji", status_code=303)