import unittest

if __package__:
    from .report import render, cells
else:
    from report import render, cells


class ReportTests(unittest.TestCase):
    def test_table(self):
        table = "| Метрика | Значение |\n|:---|---:|\n| Память Prometheus | **110 MiB** |"
        self.assertIn("│", render(table, 64)[0][0])
        rows = render(table, 22)
        self.assertIn(("Значение: 110 MiB", ""), rows)
        self.assertTrue(all(cells(text) <= 22 for text, _ in rows))

    def test_code(self):
        query = '  rate(http_total{job="mai-agent"}[5m]) * 100'
        rows = render("```promql\n"+query+"\n```", 23)
        self.assertEqual("".join(s[2:] for s, kind in rows if kind=="code"), query)

    def test_text(self):
        rows = render("## **Нагрузка**\n- `http_total` 42\n\x1b[2J", 40)
        self.assertEqual(rows[:2], [("Нагрузка", "heading"), ("• http_total 42", "")])
        self.assertNotIn("\x1b", str(rows))

    def test_wide(self):
        self.assertTrue(all(cells(s)<=16 for s,_ in render("🔴 Проблема сервиса "*5,16)))
