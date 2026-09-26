import asyncio
from engines.api import run_api_test

async def run_load_test(
    test_data: dict,
    virtual_users: int = 5,
    concurrency: int | None = None,
) -> tuple[str, list[str]]:
    """
    Fire `virtual_users` concurrent API test coroutines and collect results.
    Uses asyncio.gather with a concurrency limit to remain non-blocking.
    """
    virtual_users = max(1, min(int(virtual_users), 100))
    concurrency = max(1, min(int(concurrency or virtual_users), virtual_users, 50))
    semaphore = asyncio.Semaphore(concurrency)

    async def run_user():
        async with semaphore:
            return await run_api_test(test_data)

    tasks    = [run_user() for _ in range(virtual_users)]
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)

    statuses = []
    for outcome in outcomes:
        if isinstance(outcome, Exception):
            statuses.append("ERROR")
        else:
            statuses.append(outcome[0])   # "SUCCESS" or "FAILED"

    overall = "SUCCESS" if all(s == "SUCCESS" for s in statuses) else "FAILED"
    summary = [
        f"Load Test — {virtual_users} Virtual Users",
        f"Concurrency: {concurrency}",
        f"Results per user: {statuses}",
        f"Overall: {overall}",
    ]
    return overall, summary