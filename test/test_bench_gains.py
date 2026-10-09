import unittest

from radio.bench_gains import parse_resumenes


class TestParseResumenes(unittest.TestCase):
    def test_enlace_todo_ok(self):
        texto = (
            "RESUMEN_TX enviados=150 errores=0 duracion=14.98 hz=10.00 esperados=150\n"
            "RESUMEN_RX recibidos=150 coinciden=150 perdidos=0 perdidos_pct=0.00 "
            "discontinuidades=0 corruptos=0 duplicados=0 tallas_malas=0 "
            "primero=ok orden=ok\n"
            "PERDIDA enviados=150 recibidos=150 perdidos=0 pct=0.00\n"
        )
        resumen = parse_resumenes(texto)
        self.assertEqual(resumen["tx"]["enviados"], 150)
        self.assertEqual(resumen["rx"]["recibidos"], 150)
        self.assertEqual(resumen["perdida"]["pct"], 0.0)
        self.assertEqual(resumen["perdida"]["perdidos"], 0)

    def test_con_perdida(self):
        texto = (
            "RESUMEN_TX enviados=150 errores=0 duracion=14.98 hz=10.00 esperados=150\n"
            "RESUMEN_RX recibidos=97 coinciden=95 perdidos=10 perdidos_pct=9.35 "
            "discontinuidades=3 corruptos=2 duplicados=0 tallas_malas=0 "
            "primero=ok orden=ko\n"
            "PERDIDA enviados=150 recibidos=97 perdidos=53 pct=35.33\n"
        )
        resumen = parse_resumenes(texto)
        self.assertEqual(resumen["rx"]["recibidos"], 97)
        self.assertEqual(resumen["rx"]["discontinuidades"], 3)
        self.assertEqual(resumen["perdida"]["pct"], 35.33)

    def test_rx_sin_resumen(self):
        texto = (
            "RESUMEN_TX enviados=150 errores=0 duracion=14.98 hz=10.00 esperados=150\n"
            "RESUMEN_RX (sin resumen: rc=1)\n"
            "PERDIDA (no calculable: falta el resumen de un lado)\n"
        )
        resumen = parse_resumenes(texto)
        self.assertEqual(resumen["tx"]["enviados"], 150)
        self.assertEqual(resumen["rx"], {})

    def test_valores_flotantes(self):
        texto = "RESUMEN_TX enviados=3 errores=0 duracion=1.98 hz=10.10 esperados=3\n"
        resumen = parse_resumenes(texto)
        self.assertEqual(resumen["tx"]["duracion"], 1.98)
        self.assertEqual(resumen["tx"]["hz"], 10.1)

    def test_sin_resumen_ninguno(self):
        self.assertEqual(parse_resumenes("logs algo\n"), {})


if __name__ == "__main__":
    unittest.main()