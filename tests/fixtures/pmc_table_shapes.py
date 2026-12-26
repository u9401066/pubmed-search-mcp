"""Trimmed tables of articles as NCBI ``efetch db=pmc`` served them in December 2026; rows and attributes are cut."""

from __future__ import annotations

#: PMC7142813: two parts with the same labels, and sub-items marked by a leading space only.
ADVERSE_EVENTS_TABLE = """<table-wrap><label>Table 3. </label><caption><title>Treatment-Emergent AEs During Part A1 and Part B</title></caption><table><col width="33.81%" span="1"/><col width="36%" span="1"/><col width="30.19%" span="1"/><thead><tr><th>Treatment-emergent AE</th><th colspan="2">No. (%) of Patients</th></tr></thead><tbody><tr><td colspan="3"><bold>Part A1</bold></td></tr><tr><td>Treatment</td><td>Risankizumab (n = 407)</td><td>Placebo (n = 100)</td></tr><tr><td>Adverse event</td><td/><td/></tr><tr><td> Any</td><td>186 (45.7)</td><td>49 (49.0)</td></tr><tr><td> Serious</td><td>8 (2.0)</td><td>8 (8.0)</td></tr><tr><td>Infections</td><td>70 (17.2)</td><td>18 (18.0)</td></tr><tr><td> Serious</td><td>1 (0.2)</td><td>1 (1.0)</td></tr><tr><td>Tuberculosis<xref rid="doi200017t3n1" ref-type="table-fn"><sup>a</sup></xref></td><td/><td/></tr><tr><td> Active</td><td>0</td><td>0</td></tr><tr><td colspan="3"><bold>Part B</bold></td></tr><tr><td>Treatment</td><td>Risankizumab/risankizumab (n = 111)</td><td>Risankizumab/placebo (n = 225)</td></tr><tr><td>Adverse event</td><td/><td/></tr><tr><td> Serious</td><td>13 (11.7)</td><td>17 (7.6)</td></tr><tr><td>Infections</td><td>66 (59.5)</td><td>105 (46.7)</td></tr><tr><td> Serious</td><td>2 (1.8)</td><td>2 (0.9)</td></tr></tbody></table><table-wrap-foot><p>Abbreviation: AE, adverse event.</p><fn><label><sup>a</sup></label><p>Tuberculosis testing was performed at screening and at the end of treatment using interferon-gamma release assay or purified protein derivative skin test.</p></fn></table-wrap-foot></table-wrap>"""

#: PMC6864949: one table as it was published and as it is right.
TWO_VERSIONS = """<p>Originally Table 2 was published as:
<table-wrap><label>Table 2</label><caption><p>Mean Hb levels (g/dL) and mean change in hemoglobin from Baseline to EOC – Dialysis, ITT Population (<italic>N</italic> = 126)</p></caption><table><thead><tr><th rowspan="2">Statistics</th><th colspan="2">ITT Population (<italic>N</italic> = 126)</th><th colspan="2">PP Population (<italic>N</italic> = 93)</th></tr><tr><th>Darbepoetin alfa (<italic>n</italic> = 63)</th><th>Erythropoietin alfa (<italic>n</italic> = 63)</th><th>Darbepoetin alfa (<italic>n</italic> = 47)</th><th>Erythropoietin alfa (<italic>n</italic> = 46)</th></tr></thead><tbody><tr><td colspan="5">Baseline</td></tr><tr><td> n</td><td>56</td><td>53</td><td>47</td><td>46</td></tr></tbody></table></table-wrap></p><p>The correct version of Table <xref rid="Tab1" ref-type="table">2</xref>, with the corrected sections indicated in bold:
<table-wrap><label>Table 2</label><caption><p>Mean Hb levels (g/dL) and mean change in hemoglobin from Baseline to EOC – Dialysis, ITT Population (<italic>N</italic> = 126)</p></caption><table><thead><tr><th rowspan="2">Statistics</th><th colspan="2">ITT Population (<italic>N</italic> = 126)</th><th colspan="2">PP Population (<italic>N</italic> = 93)</th></tr><tr><th>Darbepoetin alfa (<italic>n</italic> = 63)</th><th>Erythropoietin alfa (<italic>n</italic> = 63)</th><th>Darbepoetin alfa (<italic>n</italic> = 47)</th><th>Erythropoietin alfa (<italic>n</italic> = 46)</th></tr></thead><tbody><tr><td colspan="5">Baseline</td></tr><tr><td> n</td><td>56</td><td>53</td><td>47</td><td>46</td></tr></tbody></table></table-wrap></p>"""

#: PMID 22814578's Table 1 has blank label cells, which are U+00A0 in the source.
BLANK_LABELS_TABLE = """<table-wrap><label>Table 1</label><table><thead><tr><th>Characteristic</th><th/><th>Responders</th></tr></thead><tbody>
<tr><td>Age (years)</td><td>Median</td><td>62</td></tr>
<tr><td>\u00a0</td><td>\u00a0</td><td>\u00a0</td></tr>
<tr><td>Cancer type</td><td>Breast</td><td>34.0% (18/53)</td></tr>
<tr><td>\u00a0</td><td>Colorectal</td><td>66.0% (35/53)</td></tr></tbody></table></table-wrap>"""

#: PMID 35399551: under one sub-heading the second label has one space more than the first.
STRAY_SPACE_TABLE = """<table-wrap><label>Table 1</label><table><thead><tr><th>Variable</th><th>Value</th></tr></thead><tbody>
<tr><td colspan="2">Employment status (<italic>n</italic>, %)</td></tr>
<tr><td>\u00a0Unemployed</td><td>396 (34.7)</td></tr>
<tr><td colspan="2">Physical impairment (<italic>n</italic>, %)</td></tr>
<tr><td>\u00a0No</td><td>1094 (95.8)</td></tr>
<tr><td>\u00a0\u00a0Yes</td><td>48 (4.2)</td></tr></tbody></table></table-wrap>"""

#: PMID 35508035: two sibling rows, the second with a space of the keyboard before its label.
SIBLING_ROWS_TABLE = """<table-wrap><label>Table 2</label><table><thead><tr><th>
</th><th>N</th><th>Mean</th></tr></thead><tbody>
<tr><td>Internal</td><td>20</td><td>28.05</td></tr>
<tr><td> External</td><td>20</td><td>28.50</td></tr></tbody></table></table-wrap>"""

#: PMID 35691183: a table whose source marks no row of headings.
NO_HEADINGS_TABLE = """<table-wrap id="T1"><label>Table 1</label><caption><p>Subject characteristics</p></caption><table><tbody>
<tr><td>Age, y</td><td>26.1 ± 5.8</td></tr>
<tr><td>Race, n</td><td/></tr>
<tr><td>\u2003Caucasian</td><td>21</td></tr>
<tr><td>Waist circumference, cm</td><td>78.7 ± 6.3</td></tr></tbody></table></table-wrap>"""

#: PMC7757326, PMC9812483 and PMC12877607: a row that heads others holds a p value for all of them.
GROUPS_WITH_P_VALUES_TABLES = (
    """<table-wrap><label>Table 2</label><table><thead><tr><th>Variables</th><th>Arthroscopic surgery (20)</th><th>Open surgery(N=20)</th><th>P value</th></tr></thead><tbody>
<tr><td><bold>Quick Dash score</bold></td><td/><td/><td/></tr>
<tr><td>Preoperative</td><td>63.1 ± 3.3</td><td>71.0 ± 2.8</td><td><bold>0.006</bold></td></tr>
<tr><td>Postoperative</td><td>24.7 ± 3.0</td><td>29.3 ± 2.8</td><td><bold>&lt;0.001</bold></td></tr>
<tr><td><bold>Shoulder flexion</bold></td><td/><td/><td><bold>&lt;0.001</bold></td></tr>
<tr><td>Preoperative</td><td>91.7 ± 11.7</td><td>76.8 ± 6.0</td><td/></tr>
<tr><td>Postoperative</td><td>157.5 ± 16.1</td><td>134.1 ± 10.1</td><td><bold>&lt;0.001</bold></td></tr></tbody></table></table-wrap>""",
    """<table-wrap><label>TABLE 1</label><table><thead><tr><th>Baseline characteristics</th><th>MDP (n = 15)</th><th>CHD (n = 13)</th><th>P-value</th></tr></thead><tbody>
<tr><td colspan="4">BMI classification, n (%)</td></tr>
<tr><td>Obese (&gt;30)</td><td>1 (7)</td><td>−</td><td/></tr>
<tr><td>Food intolerance, n (%)</td><td/><td/><td>0.25<sup>a</sup></td></tr>
<tr><td>Yes</td><td>7 (47)</td><td>10 (77)</td><td/></tr></tbody></table></table-wrap>""",
    """<table-wrap><label>Table 5</label><table><thead><tr><th/><th>Normal (&lt;15%)</th><th>Mild asymmetry (15%–25%)</th><th>P<sub>interactions</sub></th></tr></thead><tbody>
<tr><td colspan="4">Stratified by IL-6 levels</td></tr>
<tr><td>\u00a0Global cognition (MoCA-T)</td><td/><td/><td>0.98</td></tr>
<tr><td>\u00a0Low IL-6</td><td>Ref.</td><td>−0.40 (−1.43, 0.63)</td><td/></tr>
<tr><td>\u00a0Delayed theme recall</td><td/><td/><td>0.13</td></tr>
<tr><td>\u00a0Low IL-6</td><td>Ref.</td><td>−0.02 (−0.57, 0.51)</td><td/></tr></tbody></table></table-wrap>""",
)

#: PMC8015038, PMC7576825, PMC6790671 (marks linked without ``sup``) and PMC12280381: raised letters and exponents.
#: Their tables have notes that open with the raised letters b and e.
MARKED_CELLS = {
    "BMI (kg/m<sup>2</sup>)<sup>b</sup>": "BMI (kg/m^2)[b]",
    "<italic>p </italic>value<sup>e</sup>": "p value[e]",
    'Central<xref ref-type="fn" rid="n1">a</xref>\n<sup>,</sup>\n<xref ref-type="fn" rid="n2">b</xref>': "Central[a] , [b]",
    'Tuberculosis<xref rid="n1" ref-type="table-fn"><sup>a</sup></xref>': "Tuberculosis[a]",
    # Letters without such a note, as they are typed in a search.
    "2.22<sup>ab</sup>": "2.22ab",
    "BRAF<sup>V600E</sup>": "BRAFV600E",
    "anti-H-2K<sup>d</sup>": "anti-H-2Kd",
    "&lt;.0001<sup>*</sup>": "<.0001*",
    "2<sup>-ΔΔCT</sup>": "2-ΔΔCT",
    "×10<sup>9</sup>/L": "×10^9/L",
    "29<sup>6/7</sup>": "29^6/7",
    "Ca<sup>2+</sup>": "Ca2+",
    "the 5<sup>th</sup> day": "the 5th day",
}
