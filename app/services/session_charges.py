"""Warmup-only broker validation; fills use a frozen local estimate schedule."""
import asyncio
import math
import httpx
from app.services.fill_simulator import IndianDerivativesFeeEngine


class SessionCharges:
    def __init__(self, session_date):
        self.session_date = session_date
        self.rates = IndianDerivativesFeeEngine.schedule(session_date)
        self.validation = {"status": "LOCAL_ESTIMATE_UNVALIDATED", "samples": []}

    def estimate(self, side, price, quantity):
        return IndianDerivativesFeeEngine.calculate_fees(
            side, price, quantity, trade_date=self.session_date, schedule=self.rates)

    async def validate(self, token, instrument_key, price, quantity, client=None):
        if not instrument_key or price <= 0 or quantity <= 0:
            self.validation = {"status": "LOCAL_ESTIMATE_UNVALIDATED", "reason": "NO_VALID_CONTRACT", "samples": []}
            return
        samples = []
        async def fetch(http):
            for side in ("BUY", "SELL"):
                response = await http.get(
                    "https://api.upstox.com/v2/charges/brokerage",
                    headers={"Authorization": f"Bearer {token}"},
                    params={"instrument_token": instrument_key, "price": price,
                            "quantity": quantity, "product": "I", "transaction_type": side})
                response.raise_for_status()
                body = response.json()
                charges = body["data"]["charges"]
                expected = self.estimate(side, price, quantity).total_fees
                broker_total = float(charges["total"])
                if not math.isfinite(broker_total) or broker_total < 0:
                    raise ValueError("invalid broker total")
                samples.append({"side": side, "price": price, "quantity": quantity,
                                "instrument_key": instrument_key, "broker_charges": charges,
                                "local_total": expected, "difference": broker_total - expected})
        try:
            if client is None:
                async with httpx.AsyncClient(timeout=3.0) as http:
                    await asyncio.wait_for(fetch(http), timeout=7.0)
            else:
                await asyncio.wait_for(fetch(client), timeout=7.0)
            # Brokerage is an explicit broker response field, not a rate inferred
            # from rounded totals. Adopt it only when both sides agree and the
            # resulting complete estimates still match the broker samples.
            brokerages = [s['broker_charges'].get('brokerage') for s in samples]
            adjusted = False
            if all(isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
                   for value in brokerages) and brokerages[0] == brokerages[1]:
                candidate_rates = {**self.rates, 'brokerage': float(brokerages[0])}
                candidate_totals = [IndianDerivativesFeeEngine.calculate_fees(
                    s['side'], s['price'], s['quantity'], trade_date=self.session_date,
                    schedule=candidate_rates).total_fees for s in samples]
                if all(abs(float(s['broker_charges']['total']) - total) <= 0.10
                       for s, total in zip(samples, candidate_totals)):
                    adjusted = candidate_rates['brokerage'] != self.rates['brokerage']
                    self.rates = candidate_rates
                    for sample, total in zip(samples, candidate_totals):
                        sample['initial_local_total'] = sample['local_total']
                        sample['local_total'] = total
                        sample['difference'] = float(sample['broker_charges']['total']) - total
            self.validation = {"status": "VALIDATED_ESTIMATE" if all(abs(s["difference"]) <= 0.10 for s in samples)
                               else "LOCAL_ESTIMATE_BROKER_MISMATCH", "samples": samples,
                               "brokerage_adjusted_from_broker": adjusted}
        except Exception as exc:
            self.validation = {"status": "LOCAL_ESTIMATE_UNVALIDATED", "reason": type(exc).__name__, "samples": samples}

    def snapshot(self):
        return {"session_date": self.session_date.isoformat(), "schedule": dict(self.rates),
                "validation": self.validation, "actual_broker_charges": False}
