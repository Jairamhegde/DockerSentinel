import unittest

from sentinel.diagnosis import dockerview


class DockerViewTest(unittest.TestCase):
    def test_history_becomes_dockerfile_lines_without_the_base(self):
        history = [{"CreatedBy": 'CMD ["sh" "app.sh"]'}, {"CreatedBy": "ENV TOKEN=abc123"},
                   {"CreatedBy": "COPY app.sh . # buildkit"}, {"CreatedBy": 'CMD ["/bin/sh"]'},
                   {"CreatedBy": "ADD alpine / # buildkit"}]
        base, lines = dockerview.from_history(history)
        self.assertEqual(len(base), 2)
        self.assertEqual(lines, ["COPY app.sh .", "ENV TOKEN=***", 'CMD ["sh", "app.sh"]'])

    def test_health_check_is_readable(self):
        line = dockerview.readable("HEALTHCHECK &{[\"CMD-SHELL\"]}")
        self.assertTrue(line.startswith("HEALTHCHECK"))
        line = dockerview.readable("HEALTHCHECK {Test:[CMD-SHELL exit 1] Interval:5s Timeout:0s Retries:2}")
        self.assertEqual(line, "HEALTHCHECK --interval=5s --retries=2 CMD exit 1")

    def test_rows_line_up_and_mark_changes(self):
        rows = dockerview.side_by_side(["WORKDIR /app", "CMD a"], ["WORKDIR /app", "COPY x .", "CMD b"])
        self.assertEqual([row["changed"] for row in rows], [False, True, True])
        self.assertEqual(rows[2], {"before": "", "after": "CMD b", "changed": True})

    def test_changed_files_behind_the_same_line(self):
        rows = dockerview.side_by_side(["COPY . ."], ["COPY . ."])
        dockerview.mark_changed_files(rows, {"build: COPY . .": "1"}, {"build: COPY . .": "2"})
        self.assertTrue(rows[0]["changed"])


if __name__ == "__main__":
    unittest.main()
