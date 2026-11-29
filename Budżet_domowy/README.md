# Budżet domowy

Kontenerowa aplikacja webowa do zarządzania budżetem domowym z pełnym API CRUD, historią zmian (audyt), miękkim usuwaniem (archiwum), pamięcią podręczną Redis, alertami wysokich wydatków, load balancingiem (Nginx), monitoringiem (Prometheus + Grafana), obsługą Kubernetes (`kind`) oraz w pełni izolowanymi testami automatycznymi (`pytest`).

---

## 1. Architektura projektu — co jest od czego?

Projekt uruchamiany przez [docker-compose.yml](./docker-compose.yml) składa się z **8 usług** działających w dedykowanej sieci mostkowej `budget_network`:

| Usługa | Kontener / Obraz | Port na hoście | Rola w systemie |
|---|---|---|---|
| **database** | `postgres:15-alpine` (`budget_postgres`) | *brak* (tylko sieć wewnętrzna `5432`) | Relacyjna baza PostgreSQL z trwałym wolumenem `postgres_data` oraz skryptem startowym `db/init.sql` (tabele: `categories`, `transactions`, `transaction_history`, `alerts`, `stats`). |
| **redis** | `redis:7-alpine` (`budget_redis`) | `6379` | Pamięć podręczna (cache) dla podsumowania budżetu (`/api/budget/summary`, TTL 30 s, klucz `budget_summary_cache`). |
| **backend** | `./backend` (FastAPI + Uvicorn) | *brak* (tylko `expose: 8000` w sieci) | Bezstanowe REST API (CRUD, walidacja JSON, historia zmian, alerty `> 1000 PLN`, `/health`, `/metrics`). Port `8000` nie jest wystawiony na hosta, aby można było skalować repliki (`--scale backend=3`) bez konfliktu portów. |
| **nginx** | `nginx:alpine` | **`8080`** → `80` | Reverse proxy i load balancer rozdzielający ruch HTTP na wszystkie działające repliki `backend:8000` (konfiguracja w `nginx/default.conf`). |
| **frontend** | `./frontend` (FastAPI + Jinja2, `budget_frontend`) | **`3000`** → `3000` | Interfejs webowy dla użytkownika (renderowane szablony HTML). Komunikuje się z API przez `BACKEND_URL=http://nginx:80`. |
| **worker** | `./backend` (`app/worker.py`, `budget_worker`) | *brak* | Usługa działająca w tle, połączona z Redisem do asynchronicznego przetwarzania zadań. |
| **prometheus** | `prom/prometheus:latest` (`budget_prometheus`) | **`9090`** → `9090` | Zbiera co 5 s metryki z `/metrics` wszystkich replik backendu (konfiguracja w `monitoring/prometheus.yml`). |
| **grafana** | `grafana/grafana:latest` (`budget_grafana`) | **`3001`** → `3000` | Wizualizacja metryk z Prometheusa na dashboardach (np. `http_requests_total`). |

### Struktura kluczowych plików
- [docker-compose.yml](./docker-compose.yml) – definicja głównego środowiska produkcyjnego/uruchomieniowego.
- [docker-compose.test.yml](./docker-compose.test.yml) – osobny, w pełni odizolowany stos testowy (baza w RAM `tmpfs`, osobny Redis, osobny backend i runner `pytest`).
- [.env](./.env) – zmienne środowiskowe przekazywane do kontenerów (dane logowania do bazy `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DB_HOST`, `DB_PORT` oraz `BACKEND_URL`).
- [db/init.sql](./db/init.sql) – schemat bazy danych i dane początkowe ładowane przy pierwszym starcie czystego wolumenu `postgres_data`.
- [backend/app/main.py](./backend/app/main.py) – kod źródłowy REST API (FastAPI).
- [backend/tests/conftest.py](./backend/tests/conftest.py) i [backend/tests/test_api.py](./backend/tests/test_api.py) – izolowane testy automatyczne `pytest`.
- [frontend/app/main.py](./frontend/app/main.py) – warstwa prezentacji (FastAPI + szablony Jinja2 w `frontend/app/templates/`).
- [nginx/default.conf](./nginx/default.conf) – konfiguracja reverse proxy / load balancera Nginx.
- [monitoring/prometheus.yml](./monitoring/prometheus.yml) – konfiguracja zbierania metryk przez Prometheusa.
- [k8s/](./k8s) – manifesty wdrożeniowe dla klastra Kubernetes (`db.yaml`, `redis.yaml`, `backend.yaml`, `worker.yaml`, `nginx.yaml`, `frontend.yaml`).

---

## 2. Adresy usług po uruchomieniu (Docker Compose)

> **Uwaga:** API backendu jest dostępne przez **Nginx na porcie `8080`**, a nie bezpośrednio na porcie `8000` (port `8000` jest widoczny wyłącznie wewnątrz sieci `budget_network`).

| Usługa | Adres URL | Opis |
|---|---|---|
| **Aplikacja (Frontend)** | `http://localhost:3000` | Strona główna – podsumowanie budżetu i formularz dodawania transakcji |
| **Kategorie i transakcje** | `http://localhost:3000/kategorie` | Lista aktywnych i zarchiwizowanych transakcji, edycja, usuwanie, historia |
| **Alerty (Frontend)** | `http://localhost:3000/alerts` | Widok wykrytych wysokich transakcji (`> 1000 PLN`) |
| **Healthcheck API** | `http://localhost:8080/health` | Status połączenia API z PostgreSQL i Redisem |
| **Dokumentacja API (Swagger)** | `http://localhost:8080/docs` | Interaktywna dokumentacja wszystkich endpointów REST API |
| **Alerty (JSON API)** | `http://localhost:8080/api/alerts` | Lista alertów w formacie JSON |
| **Metryki Prometheusa (API)** | `http://localhost:8080/metrics` | Surowe metryki eksportowane przez backend |
| **Prometheus UI** | `http://localhost:9090` | Panel zapytań PromQL (np. `http_requests_total`) |
| **Grafana** | `http://localhost:3001` | Dashboardy monitoringu (domyślny login/hasło: `admin` / `admin`) |

---

## 3. Uruchamianie, zatrzymywanie i reset projektu (Docker Compose)

Wszystkie poniższe polecenia wykonuj z katalogu `Budżet_domowy` (tam, gdzie leży `docker-compose.yml`), przy uruchomionym **Docker Desktop**.

### Standardowe uruchomienie (z zachowaniem danych w bazie)
Buduje obrazy (jeśli zaszły zmiany w kodzie) i uruchamia wszystkie kontenery w tle:
```bash
docker compose up --build -d
```

### Uruchomienie od czystego stanu (reset bazy danych)
Zatrzymuje kontenery, **usuwa wolumen `postgres_data`** (dzięki czemu PostgreSQL ponownie wykona `db/init.sql`), a następnie buduje i uruchamia wszystko od nowa:
```bash
docker compose down -v
docker compose up --build -d
```

### Zatrzymanie projektu
- Zatrzymanie i usunięcie kontenerów **z zachowaniem danych** w bazie PostgreSQL (wolumen `postgres_data` zostaje na dysku):
  ```bash
  docker compose down
  ```
- Zatrzymanie i usunięcie kontenerów **wraz z wyczyszczeniem bazy danych** (usunięcie wolumenów):
  ```bash
  docker compose down -v
  ```

### Sprawdzanie statusu i logów
```bash
# Lista uruchomionych usług, portów i statusu healthcheck
docker compose ps

# Podgląd logów wszystkich usług na żywo
docker compose logs -f

# Podgląd logów konkretnej usługi (np. backend, frontend, worker, database, nginx)
docker compose logs -f backend
docker compose logs -f worker
```

---

## 4. Uruchamianie izolowanych testów (bez wpływu na działającą aplikację)

Testy automatyczne ([backend/tests/test_api.py](./backend/tests/test_api.py)) są zaprojektowane tak, aby **nie zakłócały pracy klienta korzystającego równocześnie z aplikacji**. Nie modyfikują produkcyjnej bazy `budget_db`, nie dodają śmieci do archiwum transakcji ani historii zmian, nie czyszczą produkcyjnego cache Redis i nie zawyżają produkcyjnych metryk Prometheus.

### Sposób 1 (zalecany): całkowicie osobny stos testowy (`docker-compose.test.yml`)
Uruchamia niezależne kontenery w osobnym projekcie Compose (`budzet_domowy_test`) i osobnej sieci (`budget_test_network`):
- `test_database` – PostgreSQL 15 w pamięci RAM (`tmpfs`, bez wolumenu `postgres_data`),
- `test_redis` – osobny Redis,
- `test_backend` – osobna instancja FastAPI bez wystawionych portów na hoście,
- `tests` – kontener uruchamiający `pytest -v` wobec `http://test_backend:8000`.

Można uruchamiać równolegle z działającą aplikacją (`docker compose up -d`):
```bash
docker compose -f docker-compose.test.yml up --build --abort-on-container-exit --exit-code-from tests
docker compose -f docker-compose.test.yml down -v
```
*(Polecenie `down -v` z flagą `-f docker-compose.test.yml` sprząta wyłącznie kontenery testowe projektu `budzet_domowy_test` i nie dotyka aplikacji produkcyjnej.)*

### Sposób 2: uruchomienie `pytest` bezpośrednio w kontenerze `backend`
```bash
docker compose exec backend pytest -v
```
W tym trybie [conftest.py](./backend/tests/conftest.py):
- nie wysyła żądań do działającego serwera `uvicorn` (nie zmienia metryk ani logów produkcji),
- uruchamia `FastAPI TestClient` w osobnym procesie,
- tworzy tymczasową bazę `budget_test_<losowe_id>` inicjalizowaną schematem z `init.sql` i **automatycznie ją usuwa** (`DROP DATABASE ... WITH (FORCE)`) po zakończeniu testów,
- używa wbudowanego `FakeRedis` w pamięci procesu zamiast produkcyjnego Redisa.

<<<<<<< HEAD
3. Prometheus + Grafana: `/metrics` na backendzie, scrape, dashboard z min. 2 panelami
    http://localhost:9090
    ]
    http://localhost:3001
        http://prometheus:9090
        http_requests_total
=======
> **Zabezpieczenie:** `conftest.py` blokuje przypadkowe uruchomienie trybu zewnętrznego przeciwko hostom produkcyjnym (`localhost`, `127.0.0.1`, `backend`, `nginx`).

---
>>>>>>> 94126937543e0e6344b110bc20da7d3cece5b106

## 5. Endpointy REST API (przez `http://localhost:8080`)

| Metoda | Endpoint | Opis |
|---|---|---|
| `GET` | `/health` | Healthcheck aplikacji (sprawdza PostgreSQL oraz Redis) |
| `GET` | `/metrics` | Metryki w formacie Prometheus (`http_requests_total`) |
| `GET` | `/api/categories` | Lista kategorii z limitami oraz sumą aktywnych wydatków |
| `GET` | `/api/budget/summary` | Podsumowanie budżetu (przychody, wydatki, bilans) z cache Redis (30 s) |
| `GET` | `/api/transactions` | Lista aktywnych transakcji (`is_deleted = FALSE`) |
| `GET` | `/api/transactions/archived` | Lista zarchiwizowanych transakcji (`is_deleted = TRUE`) |
| `GET` | `/api/transactions/{id}` | Szczegóły pojedynczej aktywnej transakcji (`404`, jeśli nie istnieje/usunięta) |
| `POST` | `/api/transactions` | Dodanie transakcji + zapis w historii (`CREATE`) + alert, gdy kwota `> 1000 PLN` |
| `PUT` | `/api/transactions/{id}` | Pełna aktualizacja transakcji + zapis różnic w historii (`UPDATE`) |
| `PATCH` | `/api/transactions/{id}` | Częściowa aktualizacja transakcji + zapis w historii (`UPDATE`) |
| `DELETE` | `/api/transactions/{id}` | Miękkie usunięcie (przeniesienie do archiwum) + zapis w historii (`DELETE`) |
| `GET` | `/api/transactions/{id}/history` | Pełna historia zmian transakcji (akcja, autor z `changed_by` / `X-User`, czas, szczegóły) |
| `GET` | `/api/alerts` | Lista zapisanych alertów wysokich transakcji |

---

## 6. Weryfikacja poszczególnych komponentów projektu

### 6.1. Cache Redis
Podsumowanie budżetu (`GET /api/budget/summary`) jest buforowane w Redisie pod kluczem `budget_summary_cache` przez 30 sekund i automatycznie unieważniane przy każdej operacji `POST` / `PUT` / `PATCH` / `DELETE`.

Sprawdzenie stanu cache w Docker Compose:
```bash
docker exec -it budget_redis redis-cli
```
Wewnątrz `redis-cli`:
```text
KEYS *
TTL budget_summary_cache
GET budget_summary_cache
```

Sprawdzenie stanu cache w Kubernetes:
```bash
kubectl exec -it deploy/redis -- redis-cli
```

### 6.2. Worker asynchroniczny
Usługa `worker` (`backend/app/worker.py`) działa niezależnie w tle i cyklicznie raportuje przetwarzanie zadań:
```bash
docker compose logs -f worker
```

### 6.3. Monitoring: Prometheus + Grafana
- **Prometheus:** `http://localhost:9090` — w pasku zapytań wpisz `http_requests_total`, aby zobaczyć liczbę żądań podzieloną na endpointy, metody HTTP i repliki backendu.
- **Grafana:** `http://localhost:3001` — dodaj źródło danych typu **Prometheus** z adresem `http://prometheus:9090`, a następnie utwórz panele z metryką `http_requests_total`.

### 6.4. Alerty / detekcja anomalii
Dodanie transakcji na kwotę **powyżej 1000 PLN** (lub edycja istniejącej transakcji z kwoty $\le 1000$ na $> 1000$ PLN) automatycznie zapisuje wpis w tabeli `alerts`:
- Podgląd w API: `http://localhost:8080/api/alerts`
- Podgląd na frontendzie: `http://localhost:3000/alerts`

### 6.5. Skalowanie bezstanowego backendu i load balancing (Nginx)
Uruchomienie 3 replik backendu:
```bash
docker compose up -d --scale backend=3
docker compose ps
docker compose restart frontend
```
Wygenerowanie ruchu testowego w PowerShell (wyłączenie keep-alive wymusza rozłożenie żądań między repliki przez Nginxa):
```powershell
1..15 | ForEach-Object { curl.exe --no-keepalive -s -o NUL -w "Req $_ -> %{http_code}`n" "http://localhost:8080/api/alerts" }
```
Weryfikacja w logach (widoczne różne identyfikatory instancji `[hostname]` z `backend-1`, `backend-2`, `backend-3`):
```bash
docker compose logs backend
```

---

## 7. Wdrożenie i uruchomienie w Kubernetes (`kind` + `kubectl`)

### 7.1. Instalacja narzędzi (Windows / Winget — jednorazowo)
```powershell
winget install Kubernetes.kind
winget install Kubernetes.kubectl

# Odświeżenie PATH w bieżącej sesji PowerShell
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
kind version
```

### 7.2. Utworzenie klastra i wdrożenie manifestów z `k8s/`
Najpierw zbuduj obrazy lokalnie (`docker compose build`), a następnie utwórz klaster i załaduj obrazy do `kind`:
```powershell
kind create cluster

# Załadowanie obrazów aplikacji i bazowych do klastra kind
kind load docker-image budet_domowy-backend:latest budet_domowy-frontend:latest budet_domowy-worker:latest postgres:15-alpine redis:7-alpine nginx:alpine

# Utworzenie ConfigMap ze skryptem inicjalizującym bazę (jeśli nie istnieje)
kubectl create configmap postgres-init-sql --from-file=init.sql=.\db\init.sql

# Wdrożenie wszystkich manifestów z katalogu k8s/
kubectl apply -f .\k8s\

# Oczekiwanie aż wszystkie pody osiągną stan Ready
kubectl wait --for=condition=Ready pods --all --timeout=120s
kubectl get pods,svc
```

*(Jeśli `kind load docker-image` ma problem z importem obrazów na Windows, można użyć alternatywnego importu przez `ctr`:)*
```powershell
docker save budet_domowy-backend:latest budet_domowy-frontend:latest budet_domowy-worker:latest -o images.tar
docker exec -i kind-control-plane ctr --namespace=k8s.io images import - < images.tar
Remove-Item images.tar
```

### 7.3. Udostępnienie usług lokalnie (`port-forward`) i weryfikacja
W osobnych oknach terminala:
```powershell
# Przekierowanie Nginx (API) na http://localhost:8080 (lub np. 18080, jeśli Docker Compose zajmuje 8080)
kubectl port-forward svc/budget-nginx 8080:8080

# Przekierowanie Frontendu na http://localhost:3000
kubectl port-forward svc/budget-frontend 3000:3000
```

Test działania API oraz rozkładania ruchu (nagłówek `X-Backend-Instance` zwraca nazwę poda):
```powershell
curl.exe -s http://localhost:8080/health
1..6 | ForEach-Object { $r = curl.exe -s -i http://localhost:8080/health; ($r -split "`r?`n" | Where-Object { $_ -match "^HTTP/|x-backend-instance:|^\{" }) -join " | " }
```

### 7.4. Skalowanie i diagnostyka w Kubernetes
```powershell
# Skalowanie backendu do 2 (lub więcej) replik
kubectl scale deployment/budget-backend --replicas=2

# Wygenerowanie ruchu przez frontend i sprawdzenie logów replik backendu
1..15 | ForEach-Object { Invoke-WebRequest -Uri "http://localhost:3000/" -UseBasicParsing | Out-Null }
kubectl logs -l app=budget-backend --tail=15 --max-log-requests=5

# Przydatne polecenia diagnostyczne
kubectl get pods -o wide
kubectl get configmap
kubectl describe pvc postgres-pvc
kubectl describe configmap postgres-init-sql
kubectl logs -l app=budget-nginx --tail=8
kubectl logs deploy/budget-frontend --tail=20
```

### 7.5. Wznawianie i usuwanie klastra `kind`
Po restarcie komputera lub Docker Desktop:
```powershell
kind get clusters
docker ps -a --filter "name=kind"
docker start kind-control-plane
kubectl wait --for=condition=Ready pods --all --timeout=120s
```
Całkowite usunięcie zasobów lub całego klastra:
```powershell
kubectl delete -f .\k8s\
kind delete cluster
```

---

## 8. Wykorzystanie i przepływ danych w formacie JSON

W architekturze aplikacji JSON pełni rolę głównego formatu wymiany danych pomiędzy warstwą prezentacji (frontendem) a warstwą logiki biznesowej (backendem REST API) oraz jest wykorzystywany do serializacji danych w pamięci podręcznej Redis.

1. **Przepływ danych pomiędzy przeglądarką, frontendem a backendem:**
   - **Warstwa przeglądarki (HTML + Jinja2):** Użytkownik nie komunikuje się bezpośrednio z API za pomocą żądań asynchronicznych (AJAX/fetch). Szablony HTML (`index.html`, `categories.html`, `edit_transaction.html`, `history.html`, `alerts.html`) są renderowane po stronie serwera frontendu przy użyciu silnika szablonów Jinja2, a operacje modyfikacji danych są wysyłane klasycznymi formularzami HTML (`application/x-www-form-urlencoded`).
   - **Warstwa frontendu (FastAPI + `requests`):** Aplikacja frontendowa odbiera dane z formularzy (`urllib.parse.parse_qs`), konwertuje je do odpowiednich typów (`str`, `float`, `int`) i przesyła do backendu (`BACKEND_URL`) w formacie JSON za pomocą biblioteki `requests`. Wywołania `requests.post(..., json=payload)` oraz `requests.put(..., json=payload)` automatycznie serializują słownik Pythona do JSON i ustawiają nagłówek `Content-Type: application/json`. Odpowiedzi z backendu są deserializowane metodą `resp.json()` i przekazywane do szablonów HTML.

2. **Struktura komunikatów JSON w REST API (Backend FastAPI):**
   - **Dane wejściowe (`POST`, `PUT`, `PATCH` dla `/api/transactions`):** Walidacja i parsowanie przychodzącego JSON-a realizowane są przez modele Pydantic (`TransactionCreate`, `TransactionPut`, `TransactionPatch`) zawierające pola `title` (`str`), `amount` (`float`), `category_id` (`int`) oraz opcjonalne `changed_by` (`Optional[str]`). W metodzie `PATCH` wszystkie pola są opcjonalne, co umożliwia częściową aktualizację zasobu.
   - **Dane wyjściowe (`GET` oraz odpowiedzi po zapisie/edycji):**
     - `GET /api/budget/summary` zwraca zagregowany obiekt JSON zawierający m.in. `status`, `db_views_counter`, `currency`, `total_income`, `total_expenses`, `balance` oraz tablicę `sample_categories`.
     - `GET /api/categories`, `GET /api/transactions`, `GET /api/transactions/archived`, `GET /api/transactions/{id}/history` oraz `GET /api/alerts` zwracają tablice obiektów JSON powstałe z wyników zapytań SQL (`RealDictCursor` w `psycopg2`), z jawnym rzutowaniem wartości liczbowych na `float` i `int`.

3. **Walidacja i obsługa błędów w formacie JSON:**
   - W przypadku przesłania niepoprawnej struktury lub błędnych typów danych w ciele żądania JSON, niestandardowy handler wyjątku `RequestValidationError` zwraca `JSONResponse` ze statusem HTTP `400` i ustandaryzowaną strukturą: `{"detail": "Błędne dane wejściowe (walidacja JSON nie powiodła się)", "errors": [...]}`.
   - Błędy logiki biznesowej (pusta nazwa transakcji, kwota $\le 0$, brak kategorii lub rekordu o podanym ID) zwracane są jako obiekty JSON poprzez `HTTPException` (`400`, `404`, `500`, `503`), a frontend odczytuje pole `detail` z odpowiedzi JSON (`resp.json().get("detail")`) i prezentuje komunikat użytkownikowi.

4. **Serializacja JSON w pamięci podręcznej Redis i rola Nginx:**
   - **Redis (`budget_summary_cache`):** W endpoincie `GET /api/budget/summary` wynikowy słownik podsumowania jest serializowany do ciągu JSON poprzez `json.dumps(result)` i zapisywany w Redisie na 30 sekund (`r.setex`). Przy kolejnych odczytach w oknie TTL dane są odtwarzane przez `json.loads(cached_summary)` bez obciążania PostgreSQL. Każda modyfikacja transakcji (`POST`, `PUT`, `PATCH`, `DELETE`) unieważnia klucz w cache (`r.delete("budget_summary_cache")`).
   - **Nginx (Reverse Proxy):** Przekazuje żądania HTTP oraz nagłówki sieciowe (`Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`) do replik backendu bez ingerencji w treść przesyłanych ładunków JSON.

---

## 9. Sekcja AI — wykorzystanie narzędzi AI w projekcie

Podczas prac nad projektem wspomagano się narzędziami AI (asystent kodowania) w następujących obszarach:
- **Projektowanie i implementacja zmian od klienta (KM3):** opracowanie schematu tabeli audytowej `transaction_history`, mechanizmu miękkiego usuwania (`is_deleted`), endpointów `PUT`/`PATCH`/`DELETE`/`history` oraz widoków historii i edycji we frontendzie.
- **Konfiguracja konteneryzacji i orkiestracji:** dopracowanie konfiguracji `docker-compose.yml` (jawna sieć `budget_network`, healthchecki i warunki `depends_on`), przygotowanie odizolowanego środowiska testowego `docker-compose.test.yml` oraz manifestów Kubernetes (`k8s/*.yaml`).
- **Testy automatyczne i izolacja:** przygotowanie zestawu testów `pytest` pokrywających CRUD, przypadki błędów (`400`, `404`), audyt historii zmian oraz pełną izolację testów (osobny stos z bazą `tmpfs` oraz `TestClient` z tymczasową bazą i `FakeRedis`), dzięki czemu uruchomienie testów nie wpływa na działającą aplikację klienta.
- **Dokumentacja:** uporządkowanie i uzupełnienie pliku `README.md` (architektura, endpointy, przepływ JSON, instrukcje uruchomienia i testowania).

Wszystkie wygenerowane propozycje były weryfikowane pod kątem zgodności z wymaganiami przedmiotu, uruchamiane w kontenerach Docker/Kubernetes oraz sprawdzane testami automatycznymi i ręcznie w przeglądarce.

