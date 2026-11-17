import os
import tempfile
import unittest

from gui.log_parsing import read_complete_lines


class TestReadCompleteLines(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "run.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def _append(self, data: bytes):
        with open(self.path, "ab") as f:
            f.write(data)

    def test_missing_file(self):
        self.assertEqual(read_complete_lines(self.path, 0), ([], 0))

    def test_only_complete_lines_consumed(self):
        self._append(b'{"a":1}\n{"b":')
        lines, offset = read_complete_lines(self.path, 0)
        self.assertEqual(lines, ['{"a":1}'])
        self.assertEqual(offset, len(b'{"a":1}\n'))

    def test_partial_line_completed_on_next_read(self):
        self._append(b'{"a":1}\n{"b":')
        _, offset = read_complete_lines(self.path, 0)
        self._append(b'2}\n')
        lines, offset2 = read_complete_lines(self.path, offset)
        self.assertEqual(lines, ['{"b":2}'])
        self.assertEqual(offset2, os.path.getsize(self.path))

    def test_multibyte_offset_is_bytes(self):
        self._append('{"m":"محدوده"}\n'.encode("utf-8"))
        lines, offset = read_complete_lines(self.path, 0)
        self.assertEqual(lines, ['{"m":"محدوده"}'])
        self.assertEqual(offset, os.path.getsize(self.path))
        self._append(b'{"x":1}\n')
        lines, _ = read_complete_lines(self.path, offset)
        self.assertEqual(lines, ['{"x":1}'])

    def test_no_new_data(self):
        self._append(b'{"a":1}\n')
        _, offset = read_complete_lines(self.path, 0)
        self.assertEqual(read_complete_lines(self.path, offset), ([], offset))


if __name__ == "__main__":
    unittest.main()
