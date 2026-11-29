def test_healthcheck(api_client):
    resp = api_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"


def test_get_transactions_list(api_client):
    resp = api_client.get("/api/transactions")
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


def test_get_categories_list(api_client):
    resp = api_client.get("/api/categories")
    assert resp.status_code == 200
    categories = resp.json()
    assert isinstance(categories, list)
    assert len(categories) >= 4
    assert all("id" in c and "name" in c and "type" in c and "spent" in c for c in categories)


def test_create_transaction_validation_errors_400(api_client):
    # Pusta nazwa
    r1 = api_client.post(
        "/api/transactions",
        json={"title": "   ", "amount": 50.0, "category_id": 1},
    )
    assert r1.status_code == 400

    # Ujemna kwota
    r2 = api_client.post(
        "/api/transactions",
        json={"title": "Test", "amount": -10.0, "category_id": 1},
    )
    assert r2.status_code == 400

    # Nieistniejąca kategoria
    r3 = api_client.post(
        "/api/transactions",
        json={"title": "Test", "amount": 25.0, "category_id": 999999},
    )
    assert r3.status_code == 400

    # Brak wymaganego pola JSON
    r4 = api_client.post(
        "/api/transactions",
        json={"title": "Brak kwoty"},
    )
    assert r4.status_code == 400


def test_get_single_transaction_not_found_404(api_client):
    resp = api_client.get("/api/transactions/999999")
    assert resp.status_code == 404


def test_update_and_delete_not_found_404(api_client):
    r_put = api_client.put(
        "/api/transactions/999999",
        json={"title": "Nie ma", "amount": 100.0, "category_id": 1},
    )
    assert r_put.status_code == 404

    r_patch = api_client.patch(
        "/api/transactions/999999",
        json={"amount": 100.0},
    )
    assert r_patch.status_code == 404

    r_del = api_client.delete("/api/transactions/999999")
    assert r_del.status_code == 404


def test_full_crud_and_client_history_audit(api_client):
    # 1. POST - utworzenie rekordu z informacją kto dodał
    create_resp = api_client.post(
        "/api/transactions",
        json={"title": "Testowy zakup", "amount": 120.50, "category_id": 3},
        headers={"X-User": "Tester_Krysia"},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    tx_id = created["id"]
    assert created["title"] == "Testowy zakup"

    # 2. GET pojedynczego zasobu
    get_resp = api_client.get(f"/api/transactions/{tx_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == tx_id

    # 3. PUT - aktualizacja rekordu i zapis w historii
    put_resp = api_client.put(
        f"/api/transactions/{tx_id}",
        json={"title": "Testowy zakup po korekcie", "amount": 150.00, "category_id": 3},
        headers={"X-User": "Audytor_Jan"},
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["amount"] == 150.0

    # Walidacja błędu 400 przy PUT
    bad_put = api_client.put(
        f"/api/transactions/{tx_id}",
        json={"title": "", "amount": 150.00, "category_id": 3},
    )
    assert bad_put.status_code == 400

    # 4. PATCH - częściowa aktualizacja rekordu + walidacja błędów 400
    bad_patch_empty = api_client.patch(f"/api/transactions/{tx_id}", json={})
    assert bad_patch_empty.status_code == 400

    bad_patch_amount = api_client.patch(f"/api/transactions/{tx_id}", json={"amount": -5.0})
    assert bad_patch_amount.status_code == 400

    bad_patch_title = api_client.patch(f"/api/transactions/{tx_id}", json={"title": "   "})
    assert bad_patch_title.status_code == 400

    bad_patch_cat = api_client.patch(f"/api/transactions/{tx_id}", json={"category_id": 999999})
    assert bad_patch_cat.status_code == 400

    patch_resp = api_client.patch(
        f"/api/transactions/{tx_id}",
        json={"amount": 175.00},
        headers={"X-User": "Audytor_Anna"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["amount"] == 175.0

    # 5. DELETE - miękkie usunięcie rekordu i zapis w historii
    del_resp = api_client.delete(
        f"/api/transactions/{tx_id}",
        headers={"X-User": "Admin_Piotr"},
    )
    assert del_resp.status_code == 200

    # Po usunięciu GET pojedynczego zasobu zwraca 404, a rekord jest widoczny w archiwum
    after_del_get = api_client.get(f"/api/transactions/{tx_id}")
    assert after_del_get.status_code == 404

    archived_resp = api_client.get("/api/transactions/archived")
    assert archived_resp.status_code == 200
    assert any(item["id"] == tx_id for item in archived_resp.json())

    # 6. GET /api/transactions/{id}/history - weryfikacja pełnej historii zmian (CREATE, UPDATE, DELETE)
    hist_resp = api_client.get(f"/api/transactions/{tx_id}/history")
    assert hist_resp.status_code == 200
    history = hist_resp.json()
    assert len(history) == 4

    assert history[0]["action"] == "CREATE"
    assert history[0]["changed_by"] == "Tester_Krysia"
    assert history[0]["changed_at"] is not None

    assert history[1]["action"] == "UPDATE"
    assert history[1]["changed_by"] == "Audytor_Jan"

    assert history[2]["action"] == "UPDATE"
    assert history[2]["changed_by"] == "Audytor_Anna"

    assert history[3]["action"] == "DELETE"
    assert history[3]["changed_by"] == "Admin_Piotr"


def test_budget_summary_cache_and_high_amount_alert(api_client):
    # Pierwsze pobranie podsumowania (zapis do izolowanego cache)
    summary_before = api_client.get("/api/budget/summary")
    assert summary_before.status_code == 200
    before_data = summary_before.json()

    # Ponowne pobranie powinno trafić w cache (ten sam db_views_counter)
    summary_cached = api_client.get("/api/budget/summary")
    assert summary_cached.status_code == 200
    assert summary_cached.json()["db_views_counter"] == before_data["db_views_counter"]

    # Dodanie wysokiej transakcji (> 1000 PLN) powinno unieważnić cache i utworzyć alert
    high_tx = api_client.post(
        "/api/transactions",
        json={"title": "Testowy duży wydatek", "amount": 1500.00, "category_id": 2},
        headers={"X-User": "Tester_Alert"},
    )
    assert high_tx.status_code == 201
    high_tx_id = high_tx.json()["id"]

    summary_after = api_client.get("/api/budget/summary")
    assert summary_after.status_code == 200
    after_data = summary_after.json()
    assert after_data["total_expenses"] == round(before_data["total_expenses"] + 1500.00, 2)
    assert after_data["db_views_counter"] == before_data["db_views_counter"] + 1

    alerts_resp = api_client.get("/api/alerts")
    assert alerts_resp.status_code == 200
    alerts = alerts_resp.json()
    assert any("Testowy duży wydatek" in a["message"] for a in alerts)

    # Sprzątanie w bazie testowej
    del_resp = api_client.delete(f"/api/transactions/{high_tx_id}", headers={"X-User": "Tester_Alert"})
    assert del_resp.status_code == 200


def test_history_not_found_404(api_client):
    resp = api_client.get("/api/transactions/999999/history")
    assert resp.status_code == 404
