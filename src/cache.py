"""Cache TTL em memória, seguro para threads, com execução única por chave."""
import threading
import time


class TTLCache:
    def __init__(self, max_entries=512):
        self._data = {}
        self._locks = {}
        self._lock = threading.Lock()
        self._max_entries = max_entries

    def _get(self, key):
        entry = self._data.get(key)
        if entry and entry[1] > time.monotonic():
            return entry[0]
        return None

    def get_or_compute(self, key, compute, ttl):
        """Devolve o valor em cache ou chama compute() uma única vez, mesmo com chamadas concorrentes.

        Valores None não são guardados (permitem nova tentativa, p.ex. após timeout).
        """
        with self._lock:
            value = self._get(key)
            if value is not None:
                return value
            key_lock = self._locks.setdefault(key, threading.Lock())
        with key_lock:
            with self._lock:
                value = self._get(key)
            if value is not None:
                return value
            value = compute()
            if value is not None:
                with self._lock:
                    if len(self._data) >= self._max_entries:
                        self._evict()
                    self._data[key] = (value, time.monotonic() + ttl)
            return value

    def _evict(self):
        now = time.monotonic()
        for k in [k for k, (_, exp) in self._data.items() if exp <= now]:
            del self._data[k]
            self._locks.pop(k, None)
        while len(self._data) >= self._max_entries:
            oldest = min(self._data, key=lambda k: self._data[k][1])
            del self._data[oldest]
            self._locks.pop(oldest, None)
