"""Stand-ins for two outside systems: the warehouse and the payment provider. Chaos Mode breaks them."""
import sqlite3

CHAOS_503 = "OL-1013"        # the provider answers 503 twice, then works
CHAOS_TIMEOUT = "OL-1017"    # the shipment is stopped, then every refund call times out


class TemporaryError(Exception):
    pass


class Backends:
    def __init__(self, con: sqlite3.Connection, chaos: bool = False):
        self.con, self.chaos, self.calls = con, chaos, 0

    # Warehouse
    def stop_shipment(self, order_id: str) -> None:
        self.con.execute("UPDATE shipments SET state='stopped' WHERE order_id=?", (order_id,))

    def restore_shipment(self, order_id: str, state: str) -> None:
        self.con.execute("UPDATE shipments SET state=? WHERE order_id=?", (state, order_id))

    # Payment provider
    def pay(self, key: str, order_id: str, amount_paise: int) -> None:
        self.calls += 1
        if self.chaos and order_id == CHAOS_503 and self.calls <= 2:
            raise TemporaryError("503 Service Unavailable")
        if self.chaos and order_id == CHAOS_TIMEOUT:
            raise TimeoutError("no answer from the payment provider")
        # The provider knows the key as well: a repeated call with the same key adds nothing.
        self.con.execute("INSERT OR IGNORE INTO provider_payments VALUES(?,?,?,'paid')", (key, order_id, amount_paise))

    def void(self, key: str, order_id: str, amount_paise: int) -> str:
        """Close the key, so that a late call can never pay. Returns 'paid' if the money had already gone out."""
        self.con.execute("INSERT OR IGNORE INTO provider_payments VALUES(?,?,?,'void')", (key, order_id, amount_paise))
        return self.con.execute("SELECT state FROM provider_payments WHERE idempotency_key=?", (key,)).fetchone()[0]
