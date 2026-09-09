"""Regression coverage for login before basket operations (issue #9).

The stateful mock models basket replacement when preservation flags are absent.
It exercises separate CLI sessions, but does not replace live API verification.
"""

import json
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

from nemlig_shopper.api import NemligAPI, NemligAPIError
from nemlig_shopper.cli import cli
from nemlig_shopper.config import API_BASE_URL


def test_separate_cli_sessions_preserve_existing_basket(mock_httpx, setup_session_mocks):
    # Start with an unrelated product, as well as testing the newly added milk.
    products = {100001: 2}
    login_requests = []

    def login(request):
        payload = json.loads(request.content)
        login_requests.append(request)
        if not (payload.get("CheckForExistingProducts") and payload.get("DoMerge")):
            products.clear()
        return httpx.Response(200, json={"RedirectUrl": "/", "MergeSuccessful": True})

    def add(request):
        payload = json.loads(request.content)
        product_id = payload["ProductId"]
        products[product_id] = products.get(product_id, 0) + payload["Quantity"]
        return httpx.Response(200, json={"Success": True})

    def basket(request):
        return httpx.Response(
            200,
            json={
                "Lines": [
                    {"ProductName": f"Product {pid}", "Quantity": qty, "Total": 12.95 * qty}
                    for pid, qty in products.items()
                ],
                "NumberOfProducts": sum(products.values()),
                "TotalProductsPrice": 12.95 * sum(products.values()),
            },
        )

    mock_httpx.post(f"{API_BASE_URL}/login").mock(side_effect=login)
    mock_httpx.post(f"{API_BASE_URL}/basket/AddToBasket").mock(side_effect=add)
    mock_httpx.get(f"{API_BASE_URL}/basket/GetBasket").mock(side_effect=basket)

    runner = CliRunner()
    with patch("nemlig_shopper.cli.get_credentials", return_value=("test@example.com", "dummy")):
        for args in (["add", "103368"], ["cart"], ["cart"]):
            # No shared client, cookies, or authentication state between commands.
            api = NemligAPI()
            try:
                with patch("nemlig_shopper.cli.get_api", return_value=api):
                    result = runner.invoke(cli, args)
                assert result.exit_code == 0, result.output
            finally:
                api.client.close()
                api.gateway_client.close()

    assert products == {100001: 2, 103368: 1}
    assert "2x Product 100001" in result.output
    assert "1x Product 103368" in result.output
    assert len(login_requests) == 3
    assert all("cookie" not in request.headers for request in login_requests)


@pytest.mark.parametrize("redirect_url", ["/", ""])
def test_failed_merge_does_not_authenticate_or_fetch_basket(mock_httpx, api_client, redirect_url):
    login = mock_httpx.post(f"{API_BASE_URL}/login").respond(
        json={"RedirectUrl": redirect_url, "MergeSuccessful": False, "CanCreateShoppingList": True}
    )
    with pytest.raises(NemligAPIError, match="(?i)basket"):
        api_client.login("test@example.com", "dummy")

    assert not api_client.is_logged_in()
    assert login.call_count == 1
    assert len(mock_httpx.calls) == 1  # No retry with destructive flags or session refresh.


def test_cli_stops_before_cart_when_login_merge_fails(mock_httpx):
    mock_httpx.post(f"{API_BASE_URL}/login").respond(
        json={"RedirectUrl": "/", "MergeSuccessful": False}
    )
    api = NemligAPI()
    try:
        with (
            patch("nemlig_shopper.cli.get_api", return_value=api),
            patch("nemlig_shopper.cli.get_credentials", return_value=("test@example.com", "dummy")),
        ):
            result = CliRunner().invoke(cli, ["cart"])
        assert result.exit_code == 1
        assert "basket" in result.output.lower()
        assert "Your cart is empty" not in result.output
        assert len(mock_httpx.calls) == 1
    finally:
        api.client.close()
        api.gateway_client.close()
