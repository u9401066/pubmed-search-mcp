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

# efetch.fcgi?db=pmc&id=9723488, Table 3 with two data rows of each panel: the <alternatives> of one table holds its
# three panels, which differ in their columns, beside an image of the whole.
EFETCH_PANEL_TABLE = """<table-wrap id="tbl3"><label>Table 3.</label><caption><p>Univariable and multivariable regression analysis assessing the association between measures of HG severity and endocrine measures in cord blood</p><p>(Coefficient values and 95 % confidence intervals)</p></caption><alternatives>
<table><thead><tr><th/><th colspan="6">C-peptide (nmol/l)</th></tr>
<tr><th/><th colspan="3">Model 1 §</th><th colspan="3">Model 2 §</th></tr>
<tr><th/><th>
<italic>β</italic>
</th><th>95 % CI</th><th>
<italic>n</italic>
</th><th>
<italic>β</italic>
</th><th>95 % CI</th><th>
<italic>n</italic>
</th></tr></thead><tbody><tr><td>PUQE-24 at inclusion</td><td>–0·00</td><td>–0·02, 0·01</td><td>58</td><td>–0·01</td><td>–0·02, 0·01</td><td>56</td></tr>
<tr><td>Average PUQE-24 first 3 weeks after inclusion</td><td>0·01</td><td>–0·01, 0·02</td><td>56</td><td>0·01</td><td>–0·01, 0·02</td><td>54</td></tr></tbody></table>
<table><thead><tr><th/><th colspan="6">Glucose (mmol/l)</th></tr>
<tr><th/><th colspan="3">Model 1 §</th><th colspan="3">Model 2 §</th></tr>
<tr><th/><th>
<italic>β</italic>
</th><th>95 % CI</th><th>
<italic>n</italic>
</th><th>
<italic>β</italic>
</th><th>95 % CI</th><th><italic>n</italic>
</th></tr></thead><tbody><tr><td>PUQE-24 at inclusion</td><td>–0·02</td><td>–0·12, 0·10</td><td>55</td><td>–0·04</td><td>–0·17, 0·08</td><td>53</td></tr>
<tr><td>Average PUQE-24 first 3 weeks after inclusion</td><td>0·06</td><td>–0·06, 0·17</td><td>54</td><td>0·06</td><td>–0·06, 0·18</td><td>52</td></tr></tbody></table>
<table><thead><tr><th/><th colspan="6">FT4 (pmol/l)</th></tr>
<tr><th/><th colspan="3">Model 1 §</th><th colspan="3">Model 2 §</th></tr>
<tr><th/><th>
<italic>β</italic>
</th><th>95 % CI</th><th>
<italic>n</italic>
</th><th>
<italic>β</italic>
</th><th>95 % CI</th><th>
<italic>n</italic>
</th></tr></thead><tbody><tr><td>PUQE-24 at inclusion</td><td>–0·05</td><td>–0·24, 0·15</td><td>45</td><td>–0·19</td><td>–0·43, 0·06</td><td>31</td></tr>
<tr><td>Average PUQE-24 first 3 weeks after inclusion</td><td>0·17</td><td>–0·07, 0·41</td><td>43</td><td>0·20</td><td>–0·09, 0·50</td><td>29</td></tr></tbody></table><graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="S0007114522000587_tab3.jpg"/></alternatives><table-wrap-foot><p>HG, hyperemesis gravidarum; FT4, free thyroxine; PUQE-24, 24-hour Pregnancy Unique Quantification of Emesis and nausea score; the PUQE-24 score can range from 3 to 15 with a higher PUQE-24 indicating more severe symptoms.</p><p>* Significant associations with a <italic>P</italic>-value &lt; 0·05 are marked with an asterisk. † Weight change is weight at baseline minus pre-pregnancy weight and can be &lt; 0 if women lost weight and can be &gt; 0 if women gained weight. ‡ Energy intake at inclusion is calculated over 24 h, measured in kilocalories and divided by 100 for regression analysis.</p><p>§ Model 1: Univariable regression analysis. Model 2: Multivariable regression analysis for c-peptide and glucose was adjusted for preterm birth, small for gestational age, maternal age and pre-pregnancy BMI. Multivariable regression analysis for FT4 was adjusted for smoking, highest finished education and maternal FT4 levels at study inclusion.</p></table-wrap-foot></table-wrap>"""

# efetch.fcgi?db=pmc&id=13317837: a table that exists only as an image.
EFETCH_IMAGE_TABLE = """<table-wrap position="anchor" id="table001"><label>Table 1.</label><caption><p>Incidence of
therapy-associated treatment-emergent adverse events of Interest.</p></caption><graphic position="float"
xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="1112266.tab1.jpg"/></table-wrap>"""

# efetch.fcgi?db=pmc&id=11658952: an equation that exists only as an image.
EFETCH_IMAGE_FORMULA = """<p>An energy conversion of 7700 kcal per kg is assumed to convert energy deficit to weight loss
as described by Equation 1:<disp-formula> <graphic position="float" xmlns:xlink="http://www.w3.org/1999/xlink"
xlink:href="S2048679024000855_eqnu1.jpg"/> </disp-formula> </p>"""

# efetch.fcgi?db=pmc&id=13826574: a box in <floats-group> that no paragraph cites.
EFETCH_FLOATING_BOX = """<boxed-text id="BX1" position="float"><caption><title>Importance:</title></caption><p id="P45">The
gut microbiome’s influence on metabolic health in PWH in SSA is not well understood.</p></boxed-text>"""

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

# NCBI efetch db=pmc PMC10678386: a conference abstract, which has no <body>.
EFETCH_CONFERENCE_ABSTRACT = f"""<?xml version="1.0"?><pmc-articleset><article xml:lang="en" article-type="abstract" dtd-version="1.4"><processing-meta base-tagset="archiving" mathml-version="3.0" table-model="xhtml" tagset-family="jats"><restricted-by>pmc</restricted-by></processing-meta><front><article-meta><article-id pub-id-type="pmcid">PMC10678386</article-id><title-group><article-title>2179. Clinical Characteristics And Outcomes of Peritoneal Dialysis-Related Peritonitis</article-title></title-group>
<abstract><title>Abstract</title><sec id="s1"><title>Background</title><p>Peritonitis is one of the most significant complications in patients undergoing peritoneal dialysis (PD).</p></sec><sec id="s2"><title>Methods</title><p>A retrospective case series in Centro M\u00e9dico Nacional 20 de Noviembre in Mexico from 2020-2022.</p></sec><sec id="s3"><title>Results</title><p>30 episodes of peritonitis associated with PD by AmpC enterobacterales were identified.</p><p>
<fig position="anchor" fig-type="figure" id="d64e124" orientation="portrait"><graphic {_XLINK} position="float" orientation="portrait" xlink:href="ofad500_2179_f1.jpg"/></fig>
</p></sec></abstract><custom-meta-group><custom-meta><meta-name>pmc-prop-pdf-only</meta-name><meta-value>no</meta-value></custom-meta></custom-meta-group></article-meta></front></article></pmc-articleset>"""

# Europe PMC fullTextXML PMC5921067 (its NCBI record has no <body>): the text is only in the PDF.
EUROPE_PMC_PDF_ONLY = f"""<article xml:lang="en" article-type="research-article"><front><article-meta><article-id pub-id-type="pmcid">PMC5921067</article-id><title-group><article-title>A Prospective Randomized Trial of the Preventive Effect of Pre\u2010operative Transcatheter Arterial Embolization against Recurrence of Hepatocellular Carcinoma</article-title></title-group>
<abstract id="abstract1"><title>Abstract</title><p>To clarify whether pre\u2010operalive transcatheter arterial embolization (TAE) improves survival after hepatectomy, a prospective randomized comparative study was done.</p></abstract></article-meta></front>
<body><sec id="_pon93_" xml:lang="en" sec-type="pdf-only-notice" disp-level="1"><title>Full Text</title><p>The Full Text of this article is available as a <ext-link {_XLINK} ext-link-type="pmc-pdf" xlink:href="CAS-87-206.pdf">PDF</ext-link> (347.8 KB).</p></sec><sec id="ss1" sec-type="ref-list" disp-level="1"><title>REFERENCES</title><sec id="ss1_sec2" disp-level="2"><ref-list><ref id="b1"><label>1)</label><mixed-citation id="cit1">Yamada, R. Hepatic artery embolization in 32 patients with unresectable hepatoma.</mixed-citation></ref></ref-list></sec></sec></body></article>"""

# efetch.fcgi?db=pmc&id=5917468: the same, but the list of abbreviations is given as the body.
EFETCH_PDF_ONLY_ABBREVIATIONS = """<pmc-articleset><article article-type="research-article" xml:lang="en" dtd-version="1.4"><front><article-meta><article-id pub-id-type="pmcid">PMC5917468</article-id>
<abstract><p>Two murine monoclonal antibodies, SK\u2010930 (isotype IgG2a) and SK\u2010117 (isotype IgG1), were produced from spleen cells of mice.</p></abstract><custom-meta-group><custom-meta><meta-name>pmc-prop-pdf-only</meta-name><meta-value>yes</meta-value></custom-meta></custom-meta-group></article-meta></front>
<body><def-list list-content="abbreviations" id="dlist-1-1" list-type="simple"><title><sup>*4</sup> Abbreviations used are:</title><def-item><term>POA</term><def><p>pancreatic oncofetal antigen</p></def></def-item><def-item><term>TAA</term><def><p>tumor\u2010associated antigen</p></def></def-item></def-list></body></article></pmc-articleset>"""

# Europe PMC fullTextXML PMC9665746: a scan, given as pictures of its pages.
EUROPE_PMC_SCAN_BODY = f"""<body><sec id="floats-group1" sec-type="scanned-pages" disp-level="1"><graphic {_XLINK} id="sp1" xlink:href="jrcollphyslond146947-0010.jpg"><label>306</label></graphic><graphic {_XLINK} id="sp2" xlink:href="jrcollphyslond146947-0011.jpg"><label>307</label></graphic></sec></body>"""

# efetch.fcgi?db=pmc&id=5927110: "PDF only" too, but with the text that PMC took from the PDF.
EFETCH_PDF_TEXT_BODY = """<body><preformat preformat-type="pmc-pdf-text" xml:space="preserve" position="float" orientation="portrait">
Jpn. J. Cancer Res. 93, 883-887, August 2002
883
Recent studies indicated that p16 and p14 inactivation owing to promoter methylation was impor-
tant for colorectal tumorigenesis. In this study, we examined the methylation status of these genes
in 86 primary colorectal cancers.
Key words: p16 -- p14 -- Methylation -- Colorectal cancer
</preformat></body>"""

# efetch.fcgi?db=pmc&id=13283691: a conference abstract whose <body> holds only its figure.
EFETCH_CONFERENCE_ABSTRACT_WITH_FIGURE = f"""<pmc-articleset><article xml:lang="en" article-type="abstract" dtd-version="1.4"><front><article-meta><article-id pub-id-type="pmcid">PMC13283691</article-id>
<abstract><sec id="section3-2325967126S00113"><title>Methods:</title><p>This retrospective cohort study included 133 patients (aged 5\u201317) with 147 knees.</p></sec><sec id="section4-2325967126S00113"><title>Results:</title><p>The omen sign was present in 39 knees (26.5%) and absent in 108 (73.5%).</p></sec></abstract></article-meta></front>
<body><fig position="float" id="fig1-2325967126S00113" orientation="portrait"><graphic {_XLINK} position="float" orientation="portrait" xlink:href="10.1177_2325967126S00113-img1.jpg"/></fig></body></article></pmc-articleset>"""

# https://pmc.ncbi.nlm.nih.gov/articles/PMC5917486/: the page of an article that is only a PDF.
PMC_PAGE_PDF_ONLY = """<html><head><link rel="canonical" href="https://pmc.ncbi.nlm.nih.gov/articles/PMC5917486/"/>
<meta name="citation_pdf_url" content="https://pmc.ncbi.nlm.nih.gov/articles/PMC5917486/pdf/CAS-79-359.pdf"/></head><body><article><section aria-label="Article content"><section class="body main-article-body"><section class="abstract" id="abstract1"><h2>Abstract</h2>
<p>The T\u2010cell receptor \u03b2\u2010chain (T\u03b2) gene expression was examined in 16 children.</p></section><section id="_pon93_" lang="en" class="pdf-only-notice"><h2 class="pmc_sec_title">Full Text</h2>
<p>The Full Text of this article is available as a <a href="/articles/instance/5917486/pdf/CAS-79-359.pdf" class="usa-link">PDF</a> (340.1 KB).</p></section></section></section></article></body></html>"""


# efetch.fcgi?db=pmc&id=6182974: the abstracts of a meeting are nested articles below an introduction. One
# of eleven, and one of PMC8628843, which has the same shape and sections.
EFETCH_ABSTRACT_COLLECTION = """<pmc-articleset><article article-type="abstract" xml:lang="en" dtd-version="1.4"><front><article-meta><article-id pub-id-type="pmcid">PMC6182974</article-id>
<title-group><article-title>Abstracts for the 36<sup>th</sup> Annual Emergencies in Medicine Conference</article-title></title-group><contrib-group><contrib contrib-type="author"><name name-style="western"><surname>Peacock</surname><given-names initials="F">Frank</given-names></name></contrib></contrib-group>
<abstract><p>The 36<sup>th</sup> Annual Emergencies in Medicine Conference was held at the Hyatt Centric Hotel in Park City, Utah, from February 25 to March 1, 2018.</p></abstract></article-meta></front>
<sub-article id="SA1" article-type="abstract"><front-stub><title-group><article-title>Development of a Metric Score for a Digital Marker of Head Injury</article-title></title-group><contrib-group><contrib contrib-type="author"><name name-style="western"><surname>Groppell</surname><given-names initials="S">Samantha</given-names></name></contrib><contrib contrib-type="author"><name name-style="western"><surname>Soto-Ruiz</surname><given-names initials="K">Karina</given-names></name></contrib></contrib-group><aff id="aff4">BrainCheck Inc., Houston, Texas, USA</aff></front-stub>
<body><p><bold>Methods:</bold> Patients completed written informed consent form approved by the IRB before enrollment. <bold>Conclusion:</bold> BrainCheck can be used to aid in the diagnosis of mTBI.</p></body></sub-article>
<sub-article id="SA8" article-type="abstract"><front><article-meta><title-group><article-title>Comparison of a novel silicone flexor tendon repair model to a porcine tendon repair model</article-title></title-group><contrib-group><contrib contrib-type="author" corresp="yes"><name name-style="western"><surname>Doucet</surname><given-names initials="VM">Veronique M.</given-names></name></contrib><aff id="af8-0640s65">From the University of Manitoba, Winnipeg, Man.</aff></contrib-group></article-meta></front>
<body><sec><title>Background</title><p>Surgical simulation has become an important component of plastic surgery residency.</p></sec><sec sec-type="methods"><title>Methods</title><p>A pilot study was completed to compare our flexor tendon repair model and a porcine tendon repair model.</p></sec><sec sec-type="results"><title>Results</title><p>Nine plastic surgery residents and 3 plastic surgeons participated in the study.</p></sec></body></sub-article></article></pmc-articleset>"""

# efetch.fcgi?db=pmc&id=11687643: an exchange of letters; the record has no text of its own and its parts no titles.
EFETCH_LETTERS = """<pmc-articleset><article xml:lang="en" article-type="letter" dtd-version="1.4"><front><article-meta><article-id pub-id-type="pmcid">PMC11687643</article-id><title-group><article-title>Cognition and Memory after Covid-19 in a Large Community Sample</article-title></title-group></article-meta></front>
<sub-article article-type="letter" id="sa1"><front-stub><contrib-group><contrib contrib-type="author" corresp="yes"><name name-style="western"><surname>Buonsenso</surname><given-names initials="D">Danilo</given-names></name></contrib><aff>Fondazione Policlinico Universitario A. Gemelli IRCCS, Rome, Italy </aff></contrib-group></front-stub>
<body><p><named-content content-type="salutation">To the Editor:</named-content> Hampshire et al. report that participants with persisting symptoms had more neurocognitive deficits.</p></body>
<back><fn-group><fn fn-type="COI-statement"><p>Dr. Buonsenso reports receiving grants to study long Covid from Pfizer and Roche.</p></fn></fn-group><ref-list><title>References</title><ref id="sa1r1"><label>1</label><mixed-citation publication-type="journal"><article-title>Cognition and memory after Covid-19 in a large community sample.</article-title><source>N Engl J Med</source><year>2024</year>;<pub-id pub-id-type="pmid">38416429</pub-id></mixed-citation></ref></ref-list></back></sub-article></article></pmc-articleset>"""

# Nested articles beside a text of its own, from efetch.fcgi?db=pmc&id=5441891, 13772995 and 12965153.
NESTED_REVIEW = """<sub-article id="SA1" article-type="article-commentary"><front-stub><title-group><article-title>Decision letter</article-title></title-group></front-stub><body><p>Thank you for submitting your article.</p></body></sub-article>
<sub-article id="SA2" article-type="reply"><front-stub><title-group><article-title>Author response</article-title></title-group></front-stub><body><p>2) Isn't a differential measure more in line with your other metrics?</p></body></sub-article>"""
NESTED_TRANSLATION = """<sub-article article-type="translation" id="s2" xml:lang="es"><front-stub><title-group><article-title>De la investigaci\u00f3n \u00absobre\u00bb los ni\u00f1os</article-title></title-group></front-stub><body><sec><title>M\u00e9todos</title><p>Estudio te\u00f3rico.</p></sec></body></sub-article>"""
NESTED_SOLUTION = """<sub-article article-type="reply" id="s1"><front-stub><title-group><article-title>Soluci\u00f3n del caso:</article-title></title-group></front-stub><body><p>Se realiz\u00f3 la resecci\u00f3n laparosc\u00f3pica de ambos tumores.</p></body></sub-article>"""

# efetch.fcgi?db=pmc&id=8210907: "PDF only" with neither a typed section nor pmc-prop-pdf-only.
EFETCH_UNMARKED_PDF_NOTICE = f"""<pmc-articleset><article article-type="abstract" xml:lang="en" dtd-version="1.4"><front><article-meta><article-id pub-id-type="pmcid">PMC8210907</article-id><title-group><article-title>Educational Lecture</article-title></title-group></article-meta></front>
<body><p>The Full Text of this article is available as a PDF.<fig id="d24e47" position="anchor" orientation="portrait"><media {_XLINK} xlink:href="expanim-70-S1-b.pdf" position="float" orientation="portrait"/></fig></p></body></article></pmc-articleset>"""

# efetch.fcgi?db=pmc&id=12600081: a conference abstract that the publisher does not let PMC hand out as text.
EFETCH_WITHHELD_CONFERENCE_ABSTRACT = """<pmc-articleset><article xml:lang="en" article-type="abstract" dtd-version="1.4"><!--The publisher of this article does not allow downloading of the full text in XML form.--><front><article-meta><article-id pub-id-type="pmcid">PMC12600081</article-id><title-group><article-title>RADT-50. SAFETY AND FEASIBILITY OF YTTRIUM-90 GLASS MICROSPHERE RADIATION THERAPY</article-title></title-group>
<abstract><title>Abstract</title><sec id="s1"><title>BACKGROUND</title><p>Glioblastoma (GBM) is highly aggressive with poor prognosis.</p></sec></abstract></article-meta></front></article></pmc-articleset>"""
