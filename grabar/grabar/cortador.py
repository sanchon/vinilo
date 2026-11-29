"""Corte de las caras del vinilo por nivel, en ventanas de 0,5 s.

Las mismas medidas que ``capturar.sh``: una cara empieza con la primera
ventana por encima de −38 dB (la «pista nueva» de ``detectar_pistas``) y se
cierra solo con 45 s seguidos por debajo de −42 dB (el «Plato parado»). No
hay corte por silencio corto: si se da la vuelta al disco en menos de 45 s,
las dos caras van en la misma grabación (Hugo, 2026-11-28).

El silencio no se emite enseguida: se retiene hasta saber si vuelve la música
(entonces sale entero, es un hueco entre canciones) o si llega a 45 s
(entonces solo salen los primeros ``COLA_S`` y se cierra la cara). Antes de
empezar se guardan en un anillo los últimos ``PREVIO_S`` segundos, para no
perder el ataque de la primera nota.
"""

from __future__ import annotations

import math
import sys
from array import array
from collections import deque

TASA = 48000
CANALES = 2
BYTES_POR_MUESTRA = 2                       # 16 bit
BYTES_POR_S = TASA * CANALES * BYTES_POR_MUESTRA

VENTANA_S = 0.5
MUSICA_DB = -38.0
SILENCIO_DB = -42.0
CIERRE_S = 45
PREVIO_S = 2
COLA_S = 2
# Un corte con al menos esto de silencio retenido llega tras el final de una
# canción, no a media canción (los huecos entre canciones son de 2–4 s).
CORTE_EN_SILENCIO_S = 5

_VENTANA = int(BYTES_POR_S * VENTANA_S)
_V_CIERRE = int(CIERRE_S / VENTANA_S)
_V_PREVIO = int(PREVIO_S / VENTANA_S)
_V_COLA = int(COLA_S / VENTANA_S)
_V_CORTE_EN_SILENCIO = int(CORTE_EN_SILENCIO_S / VENTANA_S)
SILENCIO_MIN_S = 1.0            # un tramo más corto no cuenta como silencio de la toma

Evento = tuple  # ("empieza", None) | ("audio", bytes) | ("cierra", "silencio" | "corte" | "corte_en_silencio")


def nivel_db(bloque: bytes) -> float:
    """RMS de PCM s16le intercalado, en dBFS; ``-inf`` si es silencio digital."""
    muestras = array("h")
    muestras.frombytes(bloque[: len(bloque) - len(bloque) % 2])
    if sys.byteorder == "big":                                  # pragma: no cover
        muestras.byteswap()
    if not muestras:
        return float("-inf")
    potencia = sum(m * m for m in muestras) / len(muestras)
    if potencia == 0:
        return float("-inf")
    return 10 * math.log10(potencia / 32768 ** 2)


class Cortador:
    """Recibe PCM en bloques de cualquier tamaño y devuelve eventos."""

    def __init__(self) -> None:
        self._resto = b""
        self._grabando = False
        self._previo: deque[tuple[bytes, float]] = deque(maxlen=_V_PREVIO)
        self._silencio: list[bytes] = []
        # Silencios de la toma en curso (o de la última cerrada), en segundos
        # desde su primer byte: [(inicio, fin)], tramos de ≥ SILENCIO_MIN_S
        # por debajo de SILENCIO_DB. Se vacía al empezar otra toma.
        self.silencios: list[tuple[float, float]] = []
        self._t = 0.0
        self._tramo: float | None = None

    @property
    def silencio_actual(self) -> tuple[float, float] | None:
        """El silencio en curso dentro de la toma: (segundo en que empezó,
        cuánto dura), o None si no graba o suena música."""
        if not self._grabando or not self._silencio:
            return None
        return self._t, len(self._silencio) * VENTANA_S

    def _cuenta(self, silencio: bool) -> None:
        """Una ventana más dentro de la toma (en el orden en que se emite)."""
        if silencio:
            if self._tramo is None:
                self._tramo = self._t
        else:
            self._cierra_tramo()
        self._t += VENTANA_S

    def _cierra_tramo(self) -> None:
        if self._tramo is not None and self._t - self._tramo >= SILENCIO_MIN_S:
            self.silencios.append((self._tramo, self._t))
        self._tramo = None

    def alimentar(self, bloque: bytes) -> list[Evento]:
        datos = self._resto + bloque
        eventos: list[Evento] = []
        fin = len(datos) - len(datos) % _VENTANA
        for i in range(0, fin, _VENTANA):
            eventos += self._ventana(datos[i:i + _VENTANA])
        self._resto = datos[fin:]
        return eventos

    def cortar(self) -> list[Evento]:
        """El stream se ha acabado: si había cara, se cierra como cortada
        (``"corte"``), o como ``"corte_en_silencio"`` si llevaba ya
        ``CORTE_EN_SILENCIO_S`` de silencio (se pausó tras acabar la cara)."""
        grabando, silencio = self._grabando, self._silencio
        if grabando and len(silencio) >= _V_CORTE_EN_SILENCIO:
            for _ in silencio[:_V_COLA]:
                self._cuenta(True)
        self._cierra_tramo()
        silencios = self.silencios
        self.__init__()
        self.silencios = silencios
        if not grabando:
            return []
        if len(silencio) >= _V_CORTE_EN_SILENCIO:
            return [("audio", b"".join(silencio[:_V_COLA])), ("cierra", "corte_en_silencio")]
        return [("cierra", "corte")]

    def _ventana(self, v: bytes) -> list[Evento]:
        db = nivel_db(v)
        if not self._grabando:
            if db > MUSICA_DB:
                self._grabando = True
                self.silencios, self._t, self._tramo = [], 0.0, None
                for _, db_previo in self._previo:
                    self._cuenta(db_previo < SILENCIO_DB)
                self._cuenta(False)
                previo = b"".join(b for b, _ in self._previo)
                self._previo.clear()
                return [("empieza", None), ("audio", previo + v)]
            self._previo.append((v, db))
            return []
        if db < SILENCIO_DB:
            self._silencio.append(v)
            if len(self._silencio) < _V_CIERRE:
                return []
            cola = b"".join(self._silencio[:_V_COLA])
            for _ in self._silencio[:_V_COLA]:
                self._cuenta(True)
            self._cierra_tramo()
            self._silencio = []
            self._grabando = False
            return [("audio", cola), ("cierra", "silencio")]
        for _ in self._silencio:
            self._cuenta(True)
        self._cuenta(False)
        hueco = b"".join(self._silencio)
        self._silencio = []
        return [("audio", hueco + v)]
