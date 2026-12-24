"""Trimmed provider payloads as served in December 2026.

Markup, attributes and element order are copied from the live answers; long
prose and repeated rows are cut. ``EUROPE_PMC_CONVERTED`` is the second JATS
dialect Europe PMC serves for newer records, ``EFETCH_*`` are NCBI
``efetch db=pmc`` answers for the same family of articles.
"""

from __future__ import annotations

_XLINK = 'xmlns:xlink="http://www.w3.org/1999/xlink"'

_TABLE_1 = """<table-wrap id="T1" position="float"><label>Table 1</label><caption><p>Baseline characteristics of included randomised controlled trials</p></caption><table frame="hsides" rules="groups" border="0"><thead><tr><td align="left" rowspan="1" colspan="1">Ref.</td><td align="left" rowspan="1" colspan="1">Patients, <italic>n</italic><break/><break/>Remi vs. Pro</td><td align="left" rowspan="1" colspan="1">Age (years)<break/><break/>Remi vs. Pro</td><td align="left" rowspan="1" colspan="1">ASA status</td></tr></thead><tbody><tr><td align="left" rowspan="1" colspan="1">Zhang <italic>et al</italic>.<sup><xref rid="R24" ref-type="bibr">24</xref></sup></td><td align="left" rowspan="1" colspan="1">30 vs. 29</td><td align="left" rowspan="1" colspan="1">74.3 ± 10.6<break/>vs.<break/>75.0 ± 9.9 <sup>a</sup></td><td align="left" rowspan="1" colspan="1">II - III</td></tr></tbody></table><table-wrap-foot><fn id="T1fn1"><label>a</label><p>Mean ± standard deviation.</p></fn></table-wrap-foot></table-wrap>"""

# Europe PMC /PMC11377052/fullTextXML
EUROPE_PMC_CONVERTED = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS (Z39.96) Journal Archiving and Interchange DTD v1.3 20210610//EN" "JATS-archivearticle1-3-mathml3.dtd">
<article article-type="review-article"><front><article-meta><article-id pub-id-type="pmcid">PMC11377052</article-id><article-id pub-id-type="pmid">39076001</article-id>
<title-group><article-title>Remimazolam versus propofol for general anaesthesia in elderly patients</article-title></title-group>
<permissions><license><license-p>This is an open access article distributed under the Creative Commons Attribution License 4.0. <ext-link {_XLINK} xlink:href="https://creativecommons.org/licenses/by/4.0/" ext-link-type="uri">http://creativecommons.org/licenses/by/4.0</ext-link></license-p></license></permissions>
<abstract id="abstract1"><title>Abstract</title><sec id="sec1" disp-level="2"><title>BACKGROUND</title><p>Elderly patients comprise an increasing proportion.</p></sec><sec id="sec2" disp-level="2"><title>OBJECTIVES</title><p>To compare hypotension.</p></sec></abstract></article-meta></front>
<body><boxed-text id="boxed-text1" position="float"><p>This article accompanies the editorial: Hansen, Tom G.</p></boxed-text><boxed-text id="boxed-text2" position="float"><sec id="sec8" disp-level="1"><title>KEY POINTS</title><list list-type="bullet"><list-item><p>First meta-analysis to assess remimazolam for general anaesthesia in the elderly.</p></list-item><list-item><p>Compared with propofol, remimazolam decreased the risk of hypotension and bradycardia.</p></list-item></list></sec></boxed-text>
<sec id="sec15" disp-level="1"><title>Results</title><sec id="sec16" disp-level="2"><title>Study selection and characteristics</title><p>Flumazenil was used in four trials.</p>
<fig id="F1" position="float"><?disp-level 3?><label>Fig. 1</label><caption><p>PRISMA flow diagram of study screening and selection.</p></caption><alternatives><graphic {_XLINK} content-type="image" xlink:href="ejanet-41-738-g001.jpg"><?cloudpmc-path blobs/596b/11377052/6718411b0916/ejanet-41-738-g001.jpg?><?cloudpmc-bucket cdn?></graphic><graphic {_XLINK} content-type="thumb" xlink:href="ejanet-41-738-g001.gif"><?cloudpmc-path blobs/596b/11377052/09bcbb0860ac/ejanet-41-738-g001.gif?><?cloudpmc-bucket cdn?></graphic></alternatives></fig>
{_TABLE_1}<p>The risk of bias assessment is shown in SDC 2.</p></sec>
<sec id="sec17" disp-level="2"><title>Hypotension</title><p>Hypotension was less frequent.</p><fig id="F2" position="float"><?disp-level 3?><label>Fig. 2</label><caption><p>Forest plot and trial sequential analysis for the incidence of hypotension.</p></caption><alternatives><graphic {_XLINK} content-type="image" xlink:href="ejanet-41-738-g002.jpg"><?cloudpmc-path blobs/596b/11377052/f5e036221092/ejanet-41-738-g002.jpg?><?cloudpmc-bucket cdn?></graphic><graphic {_XLINK} content-type="thumb" xlink:href="ejanet-41-738-g002.gif"><?cloudpmc-path blobs/596b/11377052/a7f2e2109b9a/ejanet-41-738-g002.gif?><?cloudpmc-bucket cdn?></graphic></alternatives><p>(a) Remimazolam significantly decreased the risk of postinduction hypotension.</p></fig></sec></sec>
<sec id="ack1" sec-type="ack" disp-level="1"><title>Acknowledgements relating to this article</title><p>Assistance with the study: none.</p></sec>
<sec id="fn-group1" sec-type="fn-group" disp-level="1"><title>Footnotes</title><fn-group><fn><p>Published online 26 July 2024</p></fn></fn-group></sec>
<sec id="ref-list1" sec-type="ref-list" disp-level="1"><title>References</title><sec id="ref-list1_sec2" disp-level="2"><ref-list><ref id="R3"><label>3.</label><mixed-citation><named-content content-type="citation-string">Yang R, Wolfson M, Lewis MC. Unique aspects of the elderly surgical population. <italic>Geriatr Orthop Surg Rehabil</italic> 2011; 2:56–64. </named-content><ext-link {_XLINK} ext-link-type="doi" xlink:href="10.1177/2151458510394606"/><ext-link {_XLINK} ext-link-type="pmcid" xlink:href="PMC3597305"/><ext-link {_XLINK} ext-link-type="pmid" xlink:href="23569671"/><ext-link {_XLINK} ext-link-type="google-scholar" xlink:href="journal=Geriatr Orthop Surg Rehabil&amp;volume=2&amp;pages=56-64&amp;"/></mixed-citation></ref></ref-list></sec></sec>
<sec id="_ad93_" sec-type="associated-data" disp-level="1"><title>Associated Data</title><sec id="_adsm93_" sec-type="supplementary-materials" disp-level="2"><title>Supplementary Materials</title><supplementary-material id="SD1" position="float"><caption><p>SDC 1</p></caption></supplementary-material></sec><sec id="_adda93_" sec-type="data-availability-statement" disp-level="2"><title>Data Availability Statement</title><p>Data are available on request.</p></sec></sec></body></article>"""

# efetch db=pmc id=12049116: the table sits inside <p>.
EFETCH_TABLE_IN_PARAGRAPH = f"""<?xml version="1.0" ?><pmc-articleset><article {_XLINK} xmlns:ali="http://www.niso.org/schemas/ali/1.0/"><front><article-meta>
<title-group><article-title>Remimazolam in hypertensive patients</article-title></title-group>
<permissions><license><ali:license_ref specific-use="textmining" content-type="ccbynclicense">https://creativecommons.org/licenses/by-nc/4.0/</ali:license_ref><license-p>This work is published and licensed by Dove Medical Press Limited. The full terms are available at <ext-link ext-link-type="uri" xlink:href="https://www.dovepress.com/terms.php">https://www.dovepress.com/terms.php</ext-link></license-p></license></permissions>
<abstract><sec><title>Purpose</title><p>Post-induction hypotension (PIH) is common.</p></sec></abstract></article-meta></front>
<body><sec><title>Study Results</title><p>There were no significant differences (<xref rid="t0001" ref-type="table">Table 1</xref>).<table-wrap position="float" id="t0001"><label>Table 1</label><caption><p>Demographic and Clinical Characteristic</p></caption><table frame="hsides" rules="groups"><thead><tr><th rowspan="1" colspan="1">Characteristics</th><th rowspan="1" colspan="1">Group Propofol (n=97)</th><th rowspan="1" colspan="1">Group Remimazolam (n=99)</th><th rowspan="1" colspan="1"><italic toggle="yes">P</italic> value</th></tr></thead><tbody><tr><td rowspan="1" colspan="1">Height, mean (SD), cm</td><td rowspan="1" colspan="1">162.22±8.17</td><td rowspan="1" colspan="1">162.76±8.31</td><td rowspan="1" colspan="1">0.646</td></tr><tr><td rowspan="1" colspan="1">ASA(II/III), n (%)</td><td rowspan="1" colspan="1"/><td rowspan="1" colspan="1"/><td rowspan="1" colspan="1"/></tr></tbody></table></table-wrap></p></sec></body>
<back><ref-list>
<ref id="B1"><label>1</label><element-citation publication-type="journal"><person-group person-group-type="author"><name name-style="western"><surname>Benson</surname><given-names>DA</given-names></name><name name-style="western"><surname>Karsch-Mizrachi</surname><given-names>I</given-names></name><etal/></person-group><article-title>GenBank</article-title><source>Nucleic Acids Res.</source><year>2012</year><volume>40</volume><fpage>D48</fpage><lpage>D53</lpage><pub-id pub-id-type="pmid">22144687</pub-id><pub-id pub-id-type="doi" assigning-authority="pmc">10.1093/nar/gkr1202</pub-id><pub-id pub-id-type="pmcid">PMC3245039</pub-id></element-citation></ref>
<ref id="R3"><label>3</label><mixed-citation publication-type="journal"><person-group person-group-type="author"><name name-style="western"><surname>Yang</surname><given-names>R</given-names></name><name name-style="western"><surname>Wolfson</surname><given-names>M</given-names></name></person-group>. <article-title>Unique aspects of the elderly surgical population</article-title>. <source><italic toggle="yes">Geriatr Orthop Surg Rehabil</italic></source> <year>2011</year>; <volume>2</volume>:<fpage>56</fpage>–<lpage>64</lpage>.<pub-id pub-id-type="pmid">23569671</pub-id> <pub-id pub-id-type="doi" assigning-authority="pmc">10.1177/2151458510394606</pub-id><pub-id pub-id-type="pmcid">PMC3597305</pub-id></mixed-citation></ref>
</ref-list></back></article></pmc-articleset>"""

# efetch db=pmc id=8855601: every formula is LaTeX with a document preamble plus MathML.
EFETCH_FORMULA_ALTERNATIVES = r"""<pmc-articleset><article><front><article-meta><title-group><article-title>Ranking treatments</article-title></title-group></article-meta></front><body><sec><title>Methods</title><p>Let the evidence base form a set <inline-formula id="IEq1"><alternatives><tex-math id="M1">\documentclass[12pt]{minimal}
				\usepackage{amsmath}
				\setlength{\oddsidemargin}{-69pt}
				\begin{document}$$\mathbbm{T}=\left\{{t}_1,\dots, {t}_T\right\}$$\end{document}</tex-math><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML" id="M2"><mml:mrow><mml:mi>T</mml:mi><mml:mo>=</mml:mo><mml:msub><mml:mi>t</mml:mi><mml:mn>1</mml:mn></mml:msub></mml:mrow></mml:math><inline-graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="12874_2021_1488_Article_IEq1.gif"/></alternatives></inline-formula> of treatments.</p>
<disp-formula id="Equ1"><label>1</label><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML" id="M3" display="block"><mml:semantics><mml:mrow><mml:mi>y</mml:mi><mml:mo>=</mml:mo><mml:mi>x</mml:mi></mml:mrow><mml:annotation encoding="application/x-tex">y=x</mml:annotation></mml:semantics></mml:math></disp-formula></sec></body></article></pmc-articleset>"""

# Europe PMC and efetch PMC13878526: teaser and key points come before the abstract.
JAMA_ABSTRACTS = """<article><front><article-meta><title-group><article-title>WHISH trial</article-title></title-group>
<abstract abstract-type="teaser"><p>The Women’s Health Initiative Strong and Healthy (WHISH) randomized clinical trial compares.</p></abstract>
<abstract abstract-type="key-points"><title>Key Points</title><sec><title>Question</title><p>Does activity help?</p></sec></abstract>
<abstract><sec><title>Importance</title><p>Physical inactivity and sedentary behavior.</p></sec></abstract></article-meta></front><body><p>Body.</p></body></article>"""

# efetch db=pmc id=13878526, Table 2: merged header cells, one <td> per column below them.
EFETCH_MERGED_HEADER_TABLE = """<table-wrap position="float" id="hoi260073t2" orientation="portrait"><label>Table 2. </label><caption><title>Outcomes by Intervention Arm, All Participants</title></caption><table frame="hsides" rules="groups"><col width="23.04%" span="1"/><col width="14.11%" span="1"/><thead><tr><th rowspan="2" valign="top" align="left" scope="col" colspan="1">Primary outcomes</th><th colspan="2" valign="top" align="left" scope="colgroup" rowspan="1">Intervention (n = 24 657)</th><th colspan="2" valign="top" align="left" scope="colgroup" rowspan="1">Comparison (n = 24 674)</th><th rowspan="2" valign="top" align="left" scope="col" colspan="1">HR (95% CI)<xref rid="hoi260073t2n1" ref-type="table-fn"><sup>a</sup></xref></th><th rowspan="2" valign="top" align="left" scope="col" colspan="1"><italic toggle="yes">P</italic> value<xref rid="hoi260073t2n1" ref-type="table-fn"><sup>a</sup></xref></th></tr><tr><th valign="top" colspan="1" align="left" scope="colgroup" rowspan="1">Patients with events, No.</th><th valign="top" align="left" scope="col" rowspan="1" colspan="1">Annualized, %</th><th valign="top" align="left" scope="col" rowspan="1" colspan="1">Patients with events, No.</th><th valign="top" align="left" scope="col" rowspan="1" colspan="1">Annualized, %</th></tr></thead><tbody><tr><td valign="top" align="left" scope="row" rowspan="1" colspan="1">CVD (MI, stroke, CVD death)</td><td valign="top" align="left" rowspan="1" colspan="1">5231</td><td valign="top" align="left" rowspan="1" colspan="1">2.88</td><td valign="top" align="left" rowspan="1" colspan="1">5324</td><td valign="top" align="left" rowspan="1" colspan="1">2.92</td><td valign="top" align="left" rowspan="1" colspan="1">0.99 (0.95-1.02)</td><td valign="top" align="left" rowspan="1" colspan="1">.49</td></tr></tbody></table></table-wrap>"""

# https://pmc.ncbi.nlm.nih.gov/articles/PMC13871302/, Table 3: headers in <tbody>, full-width sub-headings.
PMC_PAGE_MERGED_HEADER_TABLE = """<section class="tw xbox font-sm" id="T3"><h4 class="obj_head">Table 3:</h4>
<div class="caption p"><p id="P46">Secondary Functional Endpoints</p></div>
<div class="tbl-box p" tabindex="0"><table class="content" frame="box" rules="all">
<colgroup span="1"><col align="left" valign="middle" span="1"></colgroup>
<tbody>
<tr>
<th rowspan="2" align="center" valign="top" colspan="1">Panel A. Continuous Outcomes</th>
<th colspan="2" align="center" valign="top" rowspan="1">Estimated Mean Averaged Across All Follow-Up Visits</th>
<th rowspan="2" align="center" valign="top" colspan="1">Estimated Difference (95% CI) RBCX - SOC</th>
</tr>
<tr>
<th align="center" valign="top" rowspan="1" colspan="1">Mean (95% CI) RBCX</th>
<th align="center" valign="top" rowspan="1" colspan="1">Mean (95% CI) SOC</th>
</tr>
<tr><td colspan="4" align="left" valign="top" rowspan="1">
<strong>CARDIOVASCULAR FUNCTION</strong>
</td></tr>
<tr>
<td align="left" valign="top" rowspan="1" colspan="1"> TRV (m/s)</td>
<td align="center" valign="top" rowspan="1" colspan="1">2.63 (2.56, 2.70)</td>
<td align="center" valign="top" rowspan="1" colspan="1">2.75 (2.68, 2.82)</td>
<td align="center" valign="top" rowspan="1" colspan="1">−0.12 (−0.22, −0.02)</td>
</tr>
</tbody></table></div></section>"""

# Europe PMC /PMC6412837/fullTextXML: tables stand outside <body>.
EUROPE_PMC_FLOATS_GROUP = """<article><front/><body><sec sec-type="intro" id="sec1-nutrients-11-00473"><title>1. Introduction</title><p>Recommendations differ (<xref ref-type="table" rid="nutrients-11-00473-t001">Table 1</xref>).</p></sec></body>
<floats-group><fig id="f1"><label>Figure 1</label><caption><p>Iron intake.</p></caption></fig><table-wrap id="nutrients-11-00473-t001" orientation="portrait" position="float"><object-id pub-id-type="pii">nutrients-11-00473-t001_Table 1</object-id><label>Table 1</label><caption><p>Examples of cereal recommendations.</p></caption><table frame="hsides" rules="groups"><thead><tr><th rowspan="1" colspan="1">Country</th><th rowspan="1" colspan="1">Wording</th></tr></thead><tbody><tr><td rowspan="2" colspan="1">France</td><td rowspan="1" colspan="1">0–4 months: no cereal intake</td></tr><tr><td rowspan="1" colspan="1">5–6 months: cereals without gluten</td></tr></tbody></table></table-wrap></floats-group></article>"""

# https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix=PMC7092803.
_S3_OBJECT = "<Contents><Key>{key}</Key><LastModified>2026-02-22T03:51:14.000Z</LastModified><Size>179952</Size><StorageClass>STANDARD</StorageClass></Contents>"


def pmc_oa_listing(prefix: str, *keys: str) -> str:
    """Bucket listing for ``prefix`` holding the given object keys."""
    contents = "".join(_S3_OBJECT.format(key=key) for key in keys)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>pmc-oa-opendata</Name>'
        f"<Prefix>{prefix}</Prefix><KeyCount>{len(keys)}</KeyCount><MaxKeys>1000</MaxKeys>"
        f"<IsTruncated>false</IsTruncated>{contents}</ListBucketResult>"
    )


# BioC_json/PMC7092803/unicode
BIOC_FIGURES = [
    {
        "documents": [
            {
                "passages": [
                    {
                        "infons": {
                            "file": "NEJMoa2001017_f1.jpg",
                            "id": "f1",
                            "section_type": "FIG",
                            "type": "fig_title_caption",
                        },
                        "text": "Chest Radiographs.",
                    },
                    {
                        "infons": {
                            "file": "NEJMoa2001017_f1.jpg",
                            "id": "f1",
                            "section_type": "FIG",
                            "type": "fig_caption",
                        },
                        "text": "Shown are chest radiographs from Patient 2.",
                    },
                    {
                        "infons": {
                            "file": "ejanet-41-738-g002.jpg",
                            "id": "F2",
                            "section_type": "FIG",
                            "type": "fig_caption",
                        },
                        "text": "Forest plot for the incidence of hypotension.",
                    },
                    {
                        "infons": {
                            "file": "ejanet-41-738-g002.jpg",
                            "id": "F2",
                            "section_type": "FIG",
                            "type": "fig",
                        },
                        "text": "(a) Remimazolam decreased the risk.",
                    },
                    {
                        "infons": {"file": "scheme.jpg", "id": "sch1", "section_type": "FIG", "type": "fig_caption"},
                        "text": "Synthesis route.",
                    },
                ]
            }
        ]
    }
]

# elink.fcgi?dbfrom=pubmed&id=40322031&cmd=llinks&retmode=json
LINKOUT = {
    "header": {"type": "elink", "version": "0.3"},
    "linksets": [
        {
            "dbfrom": "pubmed",
            "idurllist": [
                {
                    "id": "40322031",
                    "objurls": [
                        {
                            "url": {"value": "https://medlineplus.gov/lowbloodpressure.html"},
                            "linkname": "Low Blood Pressure",
                            "subjecttypes": [],
                            "categories": ["Medical"],
                            "attributes": ["free resource"],
                            "provider": {"name": "MedlinePlus Health Information", "id": "3162"},
                        },
                        {
                            "url": {"value": "https://pmc.ncbi.nlm.nih.gov/articles/pmid/40322031/"},
                            "subjecttypes": [],
                            "categories": ["Full Text Sources"],
                            "attributes": ["free resource"],
                            "provider": {"name": "PubMed Central", "id": "3494"},
                        },
                        {
                            "url": {"value": "https://doi.org/10.2147/DDDT.S510431"},
                            "subjecttypes": [],
                            "categories": ["Full Text Sources"],
                            "attributes": ["free resource"],
                            "provider": {"name": "Dove Medical Press", "id": "7093"},
                        },
                    ],
                }
            ],
        }
    ],
}
