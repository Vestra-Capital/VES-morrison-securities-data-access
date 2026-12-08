"""HTTP client for the Morrison Securities Account Equity Holdings API.

Filters equity holdings across all accounts to those with an averageCost that
is not zero (e.g. not "0E-10"), and exports the matches to a text file.

Imports the shared base configuration from ``configuration`` and exposes a
``fetch_account_equity_holdings()`` helper that performs a GET request against the
``equityholdings/v1`` endpoint.  The module is intentionally side-effect-free
on import, so it can be safely reused by tests or other Python modules.
"""

import json
from typing import Any, Dict, Iterator, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dotenv import load_dotenv

from configuration import (
    BASE_URL,
    HEADERS,
    _raise_for_status,
    fetch_data,
)

# Load environment variables from ``.env`` in the project root.
load_dotenv()

# API endpoint path for account equity holdings.
ENDPOINT_PATH: str = "/equityholdings/v1"

# Full request URL composed from shared base host and endpoint path.
API_URL: str = BASE_URL + ENDPOINT_PATH

# Account Number for testing (None to include all accounts)
ACCOUNT_NUMBER: Optional[str] = None

# Threshold: match holdings whose averageCost is not zero (not "0E-10").
AVERAGE_COST_THRESHOLD: float = 0.0

# Output file for the filtered holdings.
OUTPUT_FILE: str = "nonzero_average_cost_holdings.txt"


def _build_url(scope_item: Dict[str, Any]) -> str:
    """Build the account equity holdings API URL from a scoping item."""
    url = API_URL
    params: Dict[str, Any] = {}
    if scope_item.get("organisationCode"):
        params["organisationCode"] = scope_item["organisationCode"]
    if scope_item.get("branchCode"):
        params["branchCode"] = scope_item["branchCode"]
    if scope_item.get("adviserCode"):
        params["adviserCode"] = scope_item["adviserCode"]
    account_number = scope_item.get("accountNumber")
    if account_number:
        params["accountNumber"] = account_number
    if scope_item.get("includeZeroHoldings") is not None:
        params["includeZeroHoldings"] = (
            "true" if scope_item["includeZeroHoldings"] else "false"
        )

    if params:
        query_string = "&".join(f"{k}={v}" for k, v in params.items())
        url = f"{API_URL}?{query_string}"

    return url


def fetch_account_equity_holdings(scope_item: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch account equity holdings from the Morrison Securities API.

    Args:
        scope_item: Dictionary containing scoping parameters such as
            ``organisationCode``, ``branchCode``, ``adviserCode``,
            ``accountNumber``, and ``includeZeroHoldings``.

    Returns:
        Parsed JSON response as a dictionary.

    Raises:
        RuntimeError: If the API key is missing, the response is empty,
            the response body is not valid JSON, or the server returns
            an HTTP error.
    """
    if not HEADERS["x-api-key"]:
        raise RuntimeError("MORRISON_ACCESS_KEY is missing. Check your .env file.")

    url = _build_url(scope_item)
    print(f"Requesting: {url}")

    request = Request(url, headers=HEADERS, method="GET")

    try:
        with urlopen(request) as response:
            raw = response.read().decode("utf-8", errors="replace")

            if not raw.strip():
                raise RuntimeError("API returned an empty response.")

            try:
                return json.loads(raw)
            except json.JSONDecodeError as e:
                content_type = response.headers.get("Content-Type", "unknown")
                status = getattr(response, "status", "unknown")
                raise RuntimeError(
                    f"API returned non-JSON content (status={status}, "
                    f"Content-Type={content_type}). URL: {url} "
                    f"Response preview: {raw[:200]}"
                ) from e
    except HTTPError as e:
        _raise_for_status(e)

    raise RuntimeError("Unexpected state: request completed without returning data.")


def _iter_nonzero_average_cost_holdings(
    data: Any, context: Dict[str, Any]
) -> Iterator[Dict[str, Any]]:
    """Yield holding records whose averageCost is not zero (not 0E-10)."""
    if isinstance(data, dict):
        average_cost = data.get("averageCost")
        numeric_value: Optional[float] = None
        if isinstance(average_cost, bool):
            numeric_value = None
        elif isinstance(average_cost, (int, float)):
            numeric_value = float(average_cost)
        elif isinstance(average_cost, str):
            try:
                numeric_value = float(average_cost)
            except ValueError:
                numeric_value = None
        if numeric_value is not None and numeric_value != AVERAGE_COST_THRESHOLD:
            record = dict(context)
            record.update(data)
            yield record
        for value in data.values():
            yield from _iter_nonzero_average_cost_holdings(value, context)
    elif isinstance(data, list):
        for value in data:
            yield from _iter_nonzero_average_cost_holdings(value, context)


def save_to_txt(records: list, filepath: str) -> None:
    """Save filtered holdings to a plain text file."""
    by_account: Dict[str, list] = {}
    for record in records:
        account = str(record.get("accountNumber", "N/A"))
        by_account.setdefault(account, []).append(record)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"Holdings with averageCost != 0.0 (not 0E-10)\n")
        f.write(f"Total matches: {len(records)}\n")
        f.write("=" * 72 + "\n\n")
        for index, record in enumerate(records, start=1):
            f.write(f"--- Match {index} ---\n")
            f.write(json.dumps(record, indent=2, ensure_ascii=False))
            f.write("\n\n")

        f.write("\n" + "=" * 72 + "\n")
        f.write(f"SUMMARY - securities per account with averageCost != 0.0 (not 0E-10)\n")
        f.write("=" * 72 + "\n")
        for account in sorted(by_account):
            f.write(f"\nAccount: {account}\n")
            for record in by_account[account]:
                security_code = record.get("securityCode", "N/A")
                description = record.get("securityDescription", "N/A")
                avg_cost = record.get("averageCost", "N/A")
                isin = record.get("isin", "N/A")
                market = record.get("marketCode", "N/A")
                f.write(
                    f"  {str(security_code):<12s} "
                    f"avgCost={str(avg_cost):<12s} "
                    f"ISIN={str(isin):<14s} "
                    f"market={str(market):<6s} "
                    f"{description}\n"
                )
        f.write("\n" + "=" * 72 + "\n")


def _extract_scope_items(config: Any) -> list:
    """Extract a list of scope item dicts from the configuration API response.

    Collects every list of dicts found anywhere in the config, so multiple
    scope items (e.g. one per account) are all returned rather than just the
    first nested list encountered.
    """
    items: list = []
    if isinstance(config, list):
        items.extend(item for item in config if isinstance(item, dict))
    elif isinstance(config, dict):
        for value in config.values():
            if isinstance(value, list):
                items.extend(item for item in value if isinstance(item, dict))
        if not items:
            items = [config]
    return items


if __name__ == "__main__":
    import json as _json

    config = fetch_data()
    scope_items = _extract_scope_items(config)

    print(f"Scope items found: {len(scope_items)}")
    for idx, item in enumerate(scope_items, 1):
        print(
            f"  [{idx}] organisationCode={item.get('organisationCode')} "
            f"branchCode={item.get('branchCode')} "
            f"adviserCode={item.get('adviserCode')} "
            f"accountNumber={item.get('accountNumber', '<none>')}"
        )

    records: list = []
    for item in scope_items:
        adviser_code = item.get("adviserCode")

        call_item = dict(item)
        call_item["includeZeroHoldings"] = True

        try:
            data = fetch_account_equity_holdings(call_item)
        except RuntimeError as e:
            print(f"Skipping adviserCode={adviser_code or 'N/A'}: {e}")
            continue

        context = {
            key: value
            for key, value in item.items()
            if key in ("organisationCode", "branchCode", "adviserCode", "accountNumber")
        }

        for record in _iter_nonzero_average_cost_holdings(data, context):
            records.append(record)

    records.sort(key=lambda record: str(record.get("accountNumber", "")))

    save_to_txt(records, OUTPUT_FILE)

    print(
        f"\nTotal holdings with averageCost != 0.0 (not 0E-10): {len(records)}"
    )
    print(f"Saved filtered output to: {OUTPUT_FILE}")

    # Per-account summary of matching securities (stdout).
    by_account: Dict[str, list] = {}
    for record in records:
        account = str(record.get("accountNumber", "N/A"))
        by_account.setdefault(account, []).append(record)

    print("\n" + "=" * 72)
    print("SUMMARY - securities per account with averageCost != 0.0 (not 0E-10)")
    print("=" * 72)
    for account in sorted(by_account):
        print(f"\nAccount: {account}")
        for record in by_account[account]:
            security_code = record.get("securityCode", "N/A")
            description = record.get("securityDescription", "N/A")
            avg_cost = record.get("averageCost", "N/A")
            isin = record.get("isin", "N/A")
            market = record.get("marketCode", "N/A")
            print(
                f"  {str(security_code):<12s} "
                f"avgCost={str(avg_cost):<12s} "
                f"ISIN={str(isin):<14s} "
                f"market={str(market):<6s} "
                f"{description}"
            )
    print("\n" + "=" * 72)
