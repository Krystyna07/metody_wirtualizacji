import os
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import psycopg2
from psycopg2 import sql
import pytest
import requests

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


DEFAULT_INIT_SQL = """
CREATE TABLE IF NOT EXISTS stats (
    key TEXT PRIMARY KEY,
    val INT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    type VARCHAR(20) NOT NULL CHECK (type IN ('income', 'expense'))
);

CREATE TABLE IF NOT EXISTS transactions (
    id SERIAL PRIMARY KEY,
    title VARCHAR(200) NOT NULL,
    amount NUMERIC(10, 2) NOT NULL CHECK (amount > 0),
    category_id INT NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS transaction_history (
    id SERIAL PRIMARY KEY,
    transaction_id INT NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    action VARCHAR(20) NOT NULL CHECK (action IN ('CREATE', 'UPDATE', 'DELETE')),
    changed_by VARCHAR(100) NOT NULL DEFAULT 'System',
    changed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    details TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id SERIAL PRIMARY KEY,
    message TEXT NOT NULL,
    amount NUMERIC(10, 2) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO categories (name, type) VALUES
    ('Wynagrodzenie', 'income'),
    ('Mieszkanie', 'expense'),
    ('Jedzenie', 'expense'),
    ('Rozrywka', 'expense');

INSERT INTO transactions (title, amount, category_id) VALUES
    ('Pensja podstawowa', 3000.00, 1),
    ('Czynsz i media', 1600.00, 2),
    ('Zakupy spożywcze', 500.00, 3),
    ('Wyjście do kina', 100.00, 4);

INSERT INTO transaction_history (transaction_id, action, changed_by, details) VALUES
    (1, 'CREATE', 'Inicjalizacja systemu', 'Dodano transakcję: Pensja podstawowa (3000.00 PLN, kategoria ID: 1)'),
    (2, 'CREATE', 'Inicjalizacja systemu', 'Dodano transakcję: Czynsz i media (1600.00 PLN, kategoria ID: 2)'),
    (3, 'CREATE', 'Inicjalizacja systemu', 'Dodano transakcję: Zakupy spożywcze (500.00 PLN, kategoria ID: 3)'),
    (4, 'CREATE', 'Inicjalizacja systemu', 'Dodano transakcję: Wyjście do kina (100.00 PLN, kategoria ID: 4)');
"""


class FakeRedis:
    """Izolowany klient Redis w pamięci procesu testowego (nie dotyka produkcyjnego Redisa)."""

    def __init__(self):
        self._store = {}

    def ping(self):
        return True

    def get(self, key: str):
        item = self._store.get(key)
        if item is None:
            return None
        value, expires_at = item
        if expires_at is not None and time.monotonic() >= expires_at:
            del self._store[key]
            return None
        return value

    def setex(self, key: str, ttl_seconds: int, value: str):
        self._store[key] = (value, time.monotonic() + ttl_seconds)
        return True

    def delete(self, *keys: str):
        removed = 0
        for key in keys:
            if key in self._store:
                del self._store[key]
                removed += 1
        return removed


class ExternalAPIClient:
    """Adapter HTTP dla testów uruchamianych wobec izolowanego stosu docker-compose.test.yml."""

    def __init__(self, base_url: str, timeout: int = 5):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def request(self, method: str, path: str, **kwargs):
        kwargs.setdefault("timeout", self.timeout)
        return self.session.request(method, f"{self.base_url}{path}", **kwargs)

    def get(self, path: str, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs):
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs):
        return self.request("PUT", path, **kwargs)

    def patch(self, path: str, **kwargs):
        return self.request("PATCH", path, **kwargs)

    def delete(self, path: str, **kwargs):
        return self.request("DELETE", path, **kwargs)

    def close(self):
        self.session.close()


def _load_init_sql() -> str:
    candidate = BACKEND_DIR.parent / "db" / "init.sql"
    if candidate.is_file():
        return candidate.read_text(encoding="utf-8")
    return DEFAULT_INIT_SQL


def _connect_admin_db(host: str, port: int, user: str, password: str, fallback_db: str):
    try:
        return psycopg2.connect(
            host=host,
            port=port,
            database="postgres",
            user=user,
            password=password,
        )
    except psycopg2.OperationalError:
        return psycopg2.connect(
            host=host,
            port=port,
            database=fallback_db,
            user=user,
            password=password,
        )


def _validate_external_target(base_url: str):
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    protected_hosts = {"localhost", "127.0.0.1", "backend", "budget-backend", "nginx", "budget-nginx"}
    if host in protected_hosts and os.getenv("ALLOW_UNSAFE_EXTERNAL_TARGET") != "1":
        raise RuntimeError(
            f"Odmowa uruchomienia testów przeciwko potencjalnie produkcyjnemu adresowi '{base_url}'. "
            "Uruchom izolowane środowisko testowe: "
            "docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests"
        )


@pytest.fixture(scope="session")
def api_client():
    """
    Zapewnia całkowicie izolowanego klienta testowego:
    - TEST_MODE=external + API_BASE_URL: testy HTTP wobec wydzielonego stosu (docker-compose.test.yml)
      z osobnym PostgreSQL (tmpfs), osobnym Redisem i osobnym backendem.
    - tryb domyślny (np. `docker compose exec backend pytest`): FastAPI TestClient w osobnym procesie,
      z tymczasową bazą `budget_test_<uuid>` (tworzoną na czas testów i usuwaną po zakończeniu)
      oraz izolowanym FakeRedis w pamięci — bez żadnego wpływu na bazę, cache, logi ani metryki klienta.
    """
    test_mode = os.getenv("TEST_MODE", "isolated").strip().lower()
    api_base_url = os.getenv("API_BASE_URL", "").strip()

    if test_mode == "external":
        if not api_base_url:
            raise RuntimeError("TEST_MODE=external wymaga ustawienia zmiennej API_BASE_URL.")
        _validate_external_target(api_base_url)
        client = ExternalAPIClient(api_base_url)
        try:
            yield client
        finally:
            client.close()
        return

    if api_base_url:
        raise RuntimeError(
            "Zmienna API_BASE_URL jest ustawiona bez TEST_MODE=external. "
            "Aby nie modyfikować produkcyjnych danych klienta, użyj `docker-compose.test.yml` "
            "albo uruchom `pytest` bez API_BASE_URL (tryb izolowany)."
        )

    from fastapi.testclient import TestClient
    from app import main as app_main

    db_host = os.getenv("DB_HOST", app_main.DB_HOST)
    db_port = int(os.getenv("DB_PORT", app_main.DB_PORT))
    db_user = os.getenv("DB_USER", app_main.DB_USER)
    db_password = os.getenv("DB_PASSWORD", app_main.DB_PASSWORD)
    prod_db_name = os.getenv("DB_NAME", app_main.DB_NAME)
    test_db_name = f"budget_test_{uuid.uuid4().hex[:12]}"

    admin_conn = _connect_admin_db(db_host, db_port, db_user, db_password, prod_db_name)
    admin_conn.autocommit = True
    try:
        with admin_conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(test_db_name)))
    finally:
        admin_conn.close()

    init_conn = psycopg2.connect(
        host=db_host,
        port=db_port,
        database=test_db_name,
        user=db_user,
        password=db_password,
    )
    try:
        with init_conn.cursor() as cur:
            cur.execute(_load_init_sql())
        init_conn.commit()
    finally:
        init_conn.close()

    orig_db_name = app_main.DB_NAME
    orig_redis = app_main.r
    app_main.DB_NAME = test_db_name
    app_main.r = FakeRedis()

    try:
        with TestClient(app_main.app) as client:
            yield client
    finally:
        app_main.DB_NAME = orig_db_name
        app_main.r = orig_redis

        cleanup_conn = _connect_admin_db(db_host, db_port, db_user, db_password, prod_db_name)
        cleanup_conn.autocommit = True
        try:
            with cleanup_conn.cursor() as cur:
                cur.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(test_db_name)
                    )
                )
        finally:
            cleanup_conn.close()
