import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import openpyxl
import xlrd

from ftc import extract


def links(*targets):
    return "<Relationships>" + "".join(
        f'<Relationship Id="r{i}" Target="{target}"/>' for i, target in enumerate(targets)
    ) + "</Relationships>"


def slide(body):
    return f'<p:sld xmlns:p="p" xmlns:a="a" show="0">{body}</p:sld>'


def paragraph(text):
    return f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>"


CHART = """<c:chart xmlns:c="c" xmlns:a="a">
<c:title><a:t>Lift checks</a:t></c:title>
<c:ser><c:tx><c:strRef><c:strCache><c:pt idx="0"><c:v>Cleaning</c:v></c:pt></c:strCache></c:strRef></c:tx>
<c:cat><c:strRef><c:strCache><c:pt idx="1"><c:v>Lift|B</c:v></c:pt></c:strCache></c:strRef></c:cat>
<c:val><c:numRef><c:numCache><c:pt idx="0"><c:v>4</c:v></c:pt>
<c:pt idx="1"><c:v>7</c:v></c:pt></c:numCache></c:numRef></c:val></c:ser></c:chart>"""


class OfficeReading(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def write(self, name, parts):
        path = self.folder / name
        with zipfile.ZipFile(path, "w") as z:
            for key, value in parts.items():
                z.writestr(key, value)
        return path

    def deck(self, parts):
        return extract.extract_pptx(self.write("Lifts.pptx", parts), {})

    def test_order_and_fallback(self):
        parts = {f"ppt/slides/slide{i}.xml": slide(paragraph(f"Lift {i}")) for i in (10, 2, 1)}
        parts["ppt/_rels/presentation.xml.rels"] = links("/ppt/slides/slide10.xml", "slides/slide2.xml")

        def order():
            return [p["body"] for p in self.deck(parts)["pages"]]

        numeric = ["Lift 1", "Lift 2", "Lift 10"]
        self.assertEqual(order(), numeric)
        parts["ppt/presentation.xml"] = "<broken>"
        self.assertEqual(order(), numeric)
        parts["ppt/presentation.xml"] = (
            '<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst><p:sldId id="4" r:id="r0"/>'
            '<p:sldId r:id="r1"/><p:sldId r:id="r1"/></p:sldIdLst></p:presentation>')
        self.assertEqual(order(), ["Lift 10", "Lift 2"])
        parts["ppt/_rels/presentation.xml.rels"] = "<broken>"
        self.assertEqual(order(), numeric)

    def test_table_position_and_merges(self):
        table = ("<a:tbl><a:tr><a:tc>" + paragraph("Lift|A") + '</a:tc><a:tc hMerge="1">' +
                 paragraph("Skip") + '</a:tc></a:tr><a:tr><a:tc vMerge="1"/><a:tc>' +
                 paragraph("Cleaning") + "</a:tc></a:tr></a:tbl>")
        body = paragraph("  Contract  checks ") + table + paragraph("Lobby")
        result = self.deck({"ppt/slides/slide1.xml": slide(body)})
        self.assertEqual(result["pages"][0]["body"],
                         "Contract  checks\n\n| Lift\\|A |  |\n|---|---|\n|  | Cleaning |\n\nLobby")

    def test_slide_chart_and_bad_parts(self):
        parts = {"ppt/slides/slide1.xml": slide(paragraph("Contract")),
                 "ppt/slides/slide2.xml": slide(paragraph("Cleaning")),
                 "ppt/slides/_rels/slide2.xml.rels": links(*(f"../charts/chart{i}.xml" for i in range(3))),
                 "ppt/charts/chart0.xml": CHART,
                 "ppt/charts/chart1.xml": "<broken>",
                 "ppt/charts/chart2.xml": ('<!DOCTYPE chart>' + CHART).encode("utf-16")}
        result = self.deck(parts)
        self.assertEqual(result["pages"][0]["body"], "Contract")
        body = result["pages"][1]["body"]
        self.assertEqual(body.count("**Chart: Lift checks**"), 1)
        self.assertIn(r"| Cleaning | Lift\|B | 7 |", body)
        self.assertIn("chart1.xml", str(result["warnings"]))
        self.assertIn("DOCTYPE", str(result["warnings"]))

    def test_a_slide_that_cannot_be_read_is_an_error_and_never_an_empty_page(self):
        big = {"ppt/slides/slide1.xml": slide(paragraph("Contract" + " " * 9_000_000))}
        self.assertEqual(self.deck(big)["pages"][0]["body"], "Contract")
        with mock.patch.object(extract, "SLIDE_XML_BYTES", 32), self.assertRaises(extract.ExtractionError):
            self.deck(big)
        with self.assertRaises(extract.ExtractionError):
            self.deck({"ppt/slides/slide1.xml": "<broken>"})

    def test_a_missing_slide_is_an_error_and_a_deleted_one_is_not_read(self):
        order = ('<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst><p:sldId r:id="r0"/>%s</p:sldIdLst></p:presentation>')
        parts = {"ppt/slides/slide1.xml": slide(paragraph("Contract")), "ppt/slides/slide3.xml": slide(paragraph("Deleted")),
                 "ppt/_rels/presentation.xml.rels": links("slides/slide1.xml", "slides/slide2.xml")}
        self.assertEqual([p["body"] for p in self.deck({**parts, "ppt/presentation.xml": order % ""})["pages"]], ["Contract"])
        with self.assertRaises(extract.ExtractionError):
            self.deck({**parts, "ppt/presentation.xml": order % '<p:sldId r:id="r1"/>'})
        with self.assertRaises(extract.ExtractionError):
            self.deck({**parts, "ppt/presentation.xml": order % '<p:sldId r:id="nowhere"/>'})
        with self.assertRaises(extract.ExtractionError):
            self.deck({**parts, "ppt/presentation.xml": order % '<p:sldId r:id="r1"/>', "ppt/slides/slide2.xml": "<theme/>"})

    def test_one_wide_row_does_not_blow_up_a_table(self):
        text = extract.oldoffice.table_lines([["x"] * 1000] + [["x"]] * 1000)
        self.assertLess(len(text), 20_000)
        self.assertEqual(extract.oldoffice.table_lines([]), "")
        self.assertEqual(extract.oldoffice.table_lines([["a", "b"], ["c"]]), "| a | b |\n|---|---|\n| c |  |")

    def test_chart_category_with_two_levels(self):
        root = extract.ET.fromstring("<chart><ser><cat><lvl><pt idx='0'><v>May</v></pt></lvl><lvl><pt idx='0'><v>2026</v></pt></lvl></cat>"
                                     "<val><pt idx='0'><v>7</v></pt></val></ser></chart>")
        self.assertIn("| 2026, May | 7 |", extract.chart_text(root, "chart1.xml", []))

    def test_word_parts(self):
        header = """<w:hdr xmlns:w="w"><w:p><w:t>Lift contract</w:t>
        <w:fldSimple w:instr="PAGE"><w:t>VII</w:t></w:fldSimple>
        <w:fldChar w:fldCharType="begin"/><w:instrText> NUMPAGES </w:instrText>
        <w:fldChar w:fldCharType="separate"/><w:t>IX</w:t><w:fldChar w:fldCharType="end"/>
        </w:p><w:p><w:t>4471</w:t></w:p><w:p><w:fldSimple w:instr=" TITLE "><w:t>Lobby plan</w:t></w:fldSimple></w:p></w:hdr>"""
        parts = {f"word/header{i}.xml": header for i in range(3)}
        parts["word/_rels/document.xml.rels"] = links("header0.xml", "header1.xml", "header2.xml", "footer1.xml")
        parts["word/footer1.xml"] = '<w:ftr xmlns:w="w"><w:p><w:t>Cleaning</w:t></w:p></w:ftr>'
        parts["word/header3.xml"] = header.replace("Lift contract", "Unused")
        parts["word/charts/chart1.xml"] = CHART
        path = self.write("Contracts.docx", parts)
        with mock.patch.object(extract, "run", return_value=b"Lobby"):
            body = extract.extract_pandoc(path, {"per_file_timeout": 20})["pages"][0]["body"]
        self.assertEqual(body.split("### Charts")[0].strip(),
                         "Lobby\n\n### Top and bottom of the pages\n\nLift contract\n4471\nLobby plan\n\nCleaning")
        self.assertEqual(body.count("**Chart: Lift checks**"), 1)

    def test_workbook_charts_and_limits(self):
        path = self.folder / "Cleaning.xlsx"
        book = openpyxl.Workbook()
        book.active.append(["Contract"])
        book.save(path)
        with zipfile.ZipFile(path, "a") as z:
            z.writestr("xl/charts/chart1.xml", CHART.replace("c:cat", "c:xVal").replace("c:val", "c:yVal"))
            z.writestr("xl/charts/chart2.xml", CHART.replace("Lift checks", "Visits"))
        body = extract.extract_xlsx(path, {})["pages"][0]["body"]
        self.assertIn("### Charts", body)
        self.assertEqual(body.count(r"| Cleaning | Lift\|B | 7 |"), 2)
        with mock.patch.object(extract, "WORKBOOK_BYTES", 80):
            result = extract.extract_xlsx(path, {})
            self.assertLessEqual(len(result["pages"][0]["body"].encode()), 80)
            self.assertTrue(result["warnings"])
        with mock.patch.object(extract, "CHART_COUNT", 1), mock.patch.object(extract, "CHART_ROWS", 1):
            result = extract.extract_xlsx(path, {})
            self.assertEqual(len(result["warnings"]), 2)
            self.assertNotIn("Visits", result["pages"][0]["body"])
            self.assertEqual(result["pages"][0]["body"].count("| Cleaning |"), 1)

    def test_xls_cell_types(self):
        cells = [xlrd.sheet.Cell(kind, value) for kind, value in [
            (xlrd.XL_CELL_DATE, 1.0), (xlrd.XL_CELL_DATE, 0.5), (xlrd.XL_CELL_BOOLEAN, 1),
            (xlrd.XL_CELL_BOOLEAN, 0), (xlrd.XL_CELL_ERROR, 42), (xlrd.XL_CELL_NUMBER, 7.0),
            (xlrd.XL_CELL_DATE, 1e30)]]
        sheet = mock.Mock(ncols=len(cells), nrows=1)
        sheet.name = "Lift"
        sheet.row_values.side_effect = lambda n, start, end: [c.value for c in cells[start:end]]
        sheet.cell.side_effect = lambda n, i: cells[i]
        book = mock.Mock(nsheets=1, datemode=1)
        book.sheet_by_index.return_value = sheet
        with mock.patch("xlrd.open_workbook", return_value=book):
            body = extract.extract_xls("Lift.xls", {})["pages"][0]["body"]
        self.assertIn("| 1904-01-02 00:00:00 | 12:00:00 | True | False | #N/A | 7.0 | 1e+30 |", body)
