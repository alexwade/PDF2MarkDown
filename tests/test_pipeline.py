"""Offline tests: TEI parsing and MyST writing from a small hand-written TEI fixture."""

from pathlib import Path

import pytest
import yaml

from pdf2myst.model import Cite, Text, XRef
from pdf2myst.myst import MystWriter, WriteOptions, esc, esc_line_start
from pdf2myst.tei import parse_tei

TEI = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
 <teiHeader>
  <encodingDesc><appInfo><application version="0.9.1" ident="GROBID"/></appInfo></encodingDesc>
  <fileDesc>
   <titleStmt><title level="a" type="main">How crows plan: a test</title></titleStmt>
   <publicationStmt><availability><licence target="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</licence></availability></publicationStmt>
   <sourceDesc><biblStruct><analytic>
    <author role="corresp"><persName><forename type="first">Alice</forename><surname>Example</surname></persName>
     <email>alice@example.org</email><idno type="ORCID">0000-0002-1825-0097</idno>
     <affiliation key="aff0"><orgName type="institution">Corvid University</orgName>
      <address><settlement>Oslo</settlement><country key="NO">Norway</country></address></affiliation></author>
    <author><persName><forename type="first">Bob</forename><surname>Test</surname></persName>
     <email>bob@uh</email><affiliation key="aff0"/></author>
   </analytic><monogr><imprint><date type="published" when="2024-05-01"/></imprint></monogr>
   <idno type="DOI">10.1234/crow.1</idno></biblStruct></sourceDesc>
  </fileDesc>
  <profileDesc><abstract><div><p>Crows plan <ref type="bibr" target="#b0">[1]</ref>.</p></div></abstract>
   <textClass><keywords><term>corvids</term><term>planning</term></keywords></textClass></profileDesc>
 </teiHeader>
 <text>
  <body>
   <div><head n="1">Introduction</head>
    <p>Prior work [<ref type="bibr" target="#b0">1</ref>, <ref type="bibr" target="#b1">2</ref>] and <ref type="bibr">[9]</ref>. See <ref type="figure" target="#fig_0">Fig. 1</ref>. Cost is $5 * 2_x.</p>
    <formula xml:id="formula_0">V = r γ t<label>(1)</label></formula>
   </div>
   <div><head n="1.1">Details</head><p>Footnote here<ref type="foot" target="#foot_0">1</ref>.</p></div>
   <figure xml:id="fig_0"><head>Figure 1.</head><label>1</label><figDesc>Fig. 1. A crow.</figDesc></figure>
   <note place="foot" n="1" xml:id="foot_0">A note.</note>
  </body>
  <back>
   <div type="acknowledgement"><div><head>Acknowledgements</head><p>Thanks.</p></div></div>
   <div type="references"><listBibl>
    <biblStruct xml:id="b0"><analytic><title level="a" type="main">Crows parallel great apes</title>
     <author><persName><forename>C</forename><surname>Kabadayi</surname></persName></author></analytic>
     <monogr><title level="j">Science</title><imprint><date when="2017"/><biblScope unit="volume">357</biblScope>
     <biblScope unit="page" from="202" to="204"/></imprint></monogr><idno type="DOI">10.1126/science.aam8138</idno></biblStruct>
    <biblStruct xml:id="b1"><monogr><title level="m">Mind of the Crow</title>
     <author><persName><forename>B</forename><surname>Heinrich</surname></persName></author>
     <imprint><date when="1999"/><publisher>Cliff Street</publisher></imprint></monogr></biblStruct>
   </listBibl></div>
  </back>
 </text>
</TEI>"""


@pytest.fixture
def doc():
    return parse_tei(TEI)


def test_header(doc):
    assert doc.title == "How crows plan: a test"
    assert [a.name for a in doc.authors] == ["Alice Example", "Bob Test"]
    assert doc.authors[0].orcid == "0000-0002-1825-0097" and doc.authors[0].corresponding
    assert doc.affiliations[0].institution == "Corvid University"
    assert doc.authors[1].affiliations == ["aff1"]
    assert doc.keywords == ["corvids", "planning"] and doc.doi == "10.1234/crow.1"
    assert doc.grobid_version == "0.9.1"


def test_citation_grouping(doc):
    para = doc.body[1].inlines
    cites = [i for i in para if isinstance(i, Cite)]
    assert cites[0].targets == ["b0", "b1"]  # "[1, 2]" grouped
    assert cites[1].targets == []  # unresolved "[9]"
    assert any(isinstance(i, XRef) and i.target == "fig_0" for i in para)
    assert isinstance(para[0], Text) and "[" not in para[0].text  # wrapping bracket removed


def test_structure(doc):
    heads = [(b.level, b.text) for b in doc.body if type(b).__name__ == "Heading"]
    assert heads == [(2, "Introduction"), (3, "Details")]
    assert doc.formulas["formula_0"].label == "1"
    assert doc.footnotes["foot_0"].n == "1"
    assert [b.key for b in doc.bibliography] == ["", ""]  # keys are assigned by the writer


def test_escaping():
    assert esc("a*b_c [x] $5") == r"a\*b\_c \[x\] \$5"
    assert esc_line_start("# not a heading") == r"\# not a heading"
    assert esc_line_start("1. not a list") == r"1\. not a list"


def test_writer(doc, tmp_path: Path, monkeypatch):
    class FakeRenderer:  # no PDF: every crop "fails", exercising the fallbacks
        def __init__(self, *a, **k): ...
        def close(self): ...
        def page_size(self, p): return (612, 792)

    monkeypatch.setattr("pdf2myst.myst.PdfRenderer", FakeRenderer)
    w = MystWriter(doc, Path("paper.pdf"), tmp_path, WriteOptions())
    w.write()
    md = (tmp_path / "article.md").read_text()
    fm = yaml.safe_load(md.split("---")[1])
    assert fm["license"] == "CC-BY-4.0"
    assert "email" not in fm["authors"][1]  # malformed bob@uh dropped
    assert fm["authors"][0]["corresponding"] is True
    assert "[@kabadayi2017crows; @heinrich1999mind]" in md
    assert "\\[9\\]" in md  # unresolved citation kept as escaped text
    assert "[Fig. 1](#fig-1)" in md
    assert "```{math}\n:label: eq-1" in md  # no crop → LaTeX fallback, \gamma substituted
    assert "\\gamma" in md
    assert "[^1]: A note." in md
    assert "Fig. 1. A crow" not in md  # caption prefix stripped
    bib = (tmp_path / "references.bib").read_text()
    assert "@article{kabadayi2017crows" in bib and "doi = {10.1126/science.aam8138}" in bib
    assert "@book{heinrich1999mind" in bib
    assert w.stats.citations_linked == 2 and w.stats.citations_unresolved == 1


@pytest.mark.parametrize("text,spdx", [
    ("This article is licensed under CC BY 4.0", "CC-BY-4.0"),
    ("available under a CC-BY-NC-ND 4.0 International license", "CC-BY-NC-ND-4.0"),
    ("https://creativecommons.org/licenses/by-sa/4.0/", "CC-BY-SA-4.0"),
    ("released under CC0", "CC0-1.0"),
    ("distributed under the terms of the Creative Commons Attribution License", "CC-BY-4.0"),
    ("All rights reserved.", None),
])
def test_licence_spdx(text, spdx):
    from pdf2myst.licence import find_licence, spdx_from_text
    assert spdx_from_text(find_licence(text) or text)[0] == spdx
