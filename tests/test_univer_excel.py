# -*- coding: utf-8 -*-
import copy
import io
import unittest
from openpyxl import load_workbook
from core.univer_excel import export_univer_xlsx, validate_snapshot


def fixture():
    columns = [{'id':'info:serial','kind':'info','label':'序列号','group':'基础信息'},
               {'id':'fps_avg','kind':'metric','label':'FPS','group':'FPS'}]
    rows = [{'key':'a|r|1','cells':[{'v':'0000123','t':'0000123'}, {'v':0,'t':'0'}]},
            {'key':'a|r|2','cells':[{'v':'AB123','t':'AB123'}, {'v':59.125,'t':'59.125'}]}]
    table = {'columns':columns,'rows':rows}
    cell_data = {0:{}, 1:{}}
    for c, col in enumerate(columns):
        cell_data[0][c] = {'v':col['group'],'custom':{'pdHeader':'group','pdColumn':col['id']}}
        cell_data[1][c] = {'v':col['label'],'custom':{'pdHeader':'label','pdColumn':col['id']}}
    for r, row in enumerate(rows,2):
        cell_data[r] = {c:{'v':cell['v'],'custom':{'pdRow':row['key'],'pdColumn':columns[c]['id']}} for c, cell in enumerate(row['cells'])}
    source = {'id':'pd-source','name':'原始数据','rowCount':100,'columnCount':26,'cellData':cell_data,'columnData':{},'rowData':{},'freeze':{'xSplit':1,'ySplit':2}}
    analysis = copy.deepcopy(source)
    analysis['id']='pd-analysis'; analysis['name']='分析'
    for cells in analysis['cellData'].values():
        for cell in cells.values(): cell.pop('custom',None)
    return {'sheetOrder':['pd-source','pd-analysis'],'sheets':{'pd-source':source,'pd-analysis':analysis},'styles':{}}, table


class UniverExportTests(unittest.TestCase):
    def setUp(self): self.snapshot,self.table=fixture()
    def book(self): return load_workbook(io.BytesIO(export_univer_xlsx(self.snapshot,self.table)))
    def test_source_serial_zero_and_numeric_types(self):
        s=self.book()['原始数据']
        self.assertEqual(s['A3'].value,'0000123'); self.assertEqual(s['A3'].data_type,'s')
        self.assertEqual(s['B3'].value,0); self.assertEqual(s['B4'].value,59.125)
        self.assertEqual(s.freeze_panes,'B3')
    def test_formulas_and_literal_formula_injection(self):
        a=self.snapshot['sheets']['pd-analysis']['cellData']
        a[4]={0:{'f':'=SUM(B3:B4)'},1:{'v':'=HYPERLINK("http://evil","bad")'}}
        w=self.book()['分析']; self.assertEqual(w['A5'].data_type,'f'); self.assertEqual(w['B5'].data_type,'s')
    def test_source_numeric_tampering_is_rejected(self):
        self.snapshot['sheets']['pd-source']['cellData'][2][1]['v']=20
        with self.assertRaisesRegex(ValueError,'原始报告'): self.book()
    def test_source_identity_tampering_is_rejected(self):
        self.snapshot['sheets']['pd-source']['cellData'][2][1]['custom']['pdRow']='OTHER'
        with self.assertRaises(ValueError): self.book()
    def test_source_missing_cell_is_rejected(self):
        del self.snapshot['sheets']['pd-source']['cellData'][2][1]
        with self.assertRaisesRegex(ValueError,'完整'): self.book()
    def test_whole_row_sort_preserves_report_identity(self):
        d=self.snapshot['sheets']['pd-source']['cellData'];d[2],d[3]=d[3],d[2]
        w=self.book()['原始数据'];self.assertEqual(w['A3'].value,'AB123');self.assertEqual(w['B3'].value,59.125)
    def test_partial_sort_rejected(self):
        d=self.snapshot['sheets']['pd-source']['cellData'];d[2][1],d[3][1]=d[3][1],d[2][1]
        with self.assertRaisesRegex(ValueError,'关联'): self.book()
    def test_source_header_move_rejected(self):
        d=self.snapshot['sheets']['pd-source']['cellData'];d[0],d[1]=d[1],d[0]
        with self.assertRaises(ValueError): self.book()
    def test_styles_borders_formats_merges_and_hidden_dimensions(self):
        s=self.snapshot['sheets']['pd-analysis'];s['cellData'][2][1]['s']={'bl':1,'it':1,'fs':14,'bg':{'rgb':'#FFFF00'},'cl':{'rgb':'#FF0000'},'bd':{'b':{'s':4,'cl':{'rgb':'#000000'}}},'n':{'pattern':'0.000'},'tb':3}
        s['mergeData']=[{'startRow':6,'endRow':6,'startColumn':0,'endColumn':1}]
        s['columnData']={0:{'w':180,'hd':1}};s['rowData']={2:{'h':40,'hd':1}}
        w=self.book()['分析'];c=w['B3']
        self.assertTrue(c.font.bold);self.assertTrue(c.font.italic);self.assertEqual(c.font.sz,14)
        self.assertEqual(c.border.bottom.style,'dashed');self.assertEqual(c.number_format,'0.000');self.assertTrue(c.alignment.wrap_text)
        self.assertEqual(str(next(iter(w.merged_cells))),'A7:B7');self.assertTrue(w.column_dimensions['A'].hidden);self.assertEqual(w.row_dimensions[3].height,30)
    def test_analysis_safe_hyperlink(self):
        self.snapshot['pdLinks']={'pd-analysis':[{'row':2,'column':0,'url':'https://perfdog.qq.com/example'}]}
        self.assertEqual(self.book()['分析']['A3'].hyperlink.target,'https://perfdog.qq.com/example')
    def test_unsafe_link_is_rejected(self):
        for url in ('javascript:alert(1)','file:///C:/test','https://user:secret@host/'):
            with self.subTest(url=url):
                self.snapshot['pdLinks']={'pd-analysis':[{'row':2,'column':0,'url':url}]}
                with self.assertRaises(ValueError): self.book()
    def test_unsafe_formula_functions_are_rejected(self):
        for formula in ('=WEBSERVICE("http://evil")','=HYPERLINK("http://evil","bad")','=cmd|foo!A1',"=SUM('[external.xlsx]Sheet1'!A1)",'=INDIRECT("A1")'):
            with self.subTest(formula=formula):
                self.snapshot['sheets']['pd-analysis']['cellData'][2][1]={'f':formula}
                with self.assertRaises(ValueError): self.book()
    def test_excess_dimensions_duplicates_and_merge_bomb(self):
        changes=[lambda s:s['sheets']['pd-analysis'].update(rowCount=50001), lambda s:s.update(sheetOrder=['pd-source','pd-source']), lambda s:s['sheets']['pd-analysis'].update(mergeData=[{'startRow':0,'endRow':99,'startColumn':0,'endColumn':25}]*201)]
        for f in changes:
            self.snapshot,self.table=fixture();f(self.snapshot)
            with self.assertRaises(ValueError): self.book()
    def test_null_missing_metric_is_not_zero(self):
        self.table['rows'][0]['cells'][1]={'v':None,'t':'—'}
        self.snapshot['sheets']['pd-source']['cellData'][2][1]['v']=None
        self.assertIsNone(self.book()['原始数据']['B3'].value)
    def test_filter_values_custom_criteria_and_hidden_rows(self):
        self.snapshot['pdFilters']={'pd-analysis':{'range':{'startRow':1,'endRow':3,'startColumn':0,'endColumn':1},'columns':[{'colId':0,'filters':{'filters':['AB123']}}],'filteredRows':[2]}}
        s=self.book()['分析'];self.assertEqual(s.auto_filter.ref,'A2:B4');self.assertEqual(s.auto_filter.filterColumn[0].filters.filter,['AB123']);self.assertTrue(s.row_dimensions[3].hidden)
        self.snapshot['pdFilters']['pd-analysis']['columns']=[{'colId':1,'customFilters':{'and':1,'customFilters':[{'operator':'greaterThan','val':50}]}}]
        self.assertEqual(self.book()['分析'].auto_filter.filterColumn[0].customFilters.customFilter[0].val,'50')
    def test_conditional_number_color_scale_and_data_bar(self):
        region={'startRow':2,'endRow':3,'startColumn':1,'endColumn':1}
        rules=[{'ranges':[region],'stopIfTrue':False,'rule':{'type':'highlightCell','subType':'number','operator':'greaterThan','value':50,'style':{'bg':{'rgb':'#FFFF00'}}}},
               {'ranges':[region],'rule':{'type':'colorScale','config':[{'index':0,'value':{'type':'min'},'color':'#FF0000'},{'index':1,'value':{'type':'max'},'color':'#00FF00'}]}},
               {'ranges':[region],'rule':{'type':'dataBar','isShowValue':True,'config':{'min':{'type':'min'},'max':{'type':'max'},'positiveColor':'#0000FF'}}}]
        self.snapshot['pdConditional']={'pd-analysis':rules}
        sheet=self.book()['分析'];out=sheet.conditional_formatting[next(iter(sheet.conditional_formatting))]
        self.assertEqual([x.type for x in out],['cellIs','colorScale','dataBar']);self.assertEqual(out[0].formula,['50'])
    def test_unsupported_filter_or_conditional_is_not_silently_lost(self):
        self.snapshot['pdConditional']={'pd-analysis':[{'ranges':[{'startRow':2,'endRow':3,'startColumn':1,'endColumn':1}],'rule':{'type':'iconSet','config':[]}}]}
        with self.assertRaisesRegex(ValueError,'暂不能'):self.book()
    def test_malformed_shapes_raise_validation_errors(self):
        edits=[lambda s:s.update(sheetOrder=[{}]),lambda s:s.update(styles=[]),lambda s:s.update(pdLinks=[1]),lambda s:s['sheets']['pd-analysis'].update(mergeData=[{}]),lambda s:s['sheets']['pd-analysis'].update(freeze=[1]),lambda s:s['sheets']['pd-source']['cellData'][2][0].update(custom=['bad']),lambda s:s['sheets']['pd-analysis']['cellData'][2][0].update(s={'bd':{'t':{'s':[]}}}),lambda s:s['sheets']['pd-source']['cellData'][2][0].update(p={'body':['bad']})]
        for edit in edits:
            with self.subTest(edit=edit):
                self.snapshot,self.table=fixture();edit(self.snapshot)
                with self.assertRaises(ValueError):self.book()
    def test_column_reorder_preserves_labels_types_values_and_authentic_links(self):
        self.table['rows'][0]['cells'][0]['link']='https://perfdog.qq.com/report/real'
        d=self.snapshot['sheets']['pd-source']['cellData']
        for cells in d.values():cells[0],cells[1]=cells[1],cells[0]
        s=self.book()['原始数据']
        self.assertEqual(s['A2'].value,'FPS');self.assertEqual(s['B2'].value,'序列号')
        self.assertEqual(s['A3'].value,0);self.assertEqual(s['B3'].value,'0000123')
        self.assertEqual(s['B3'].data_type,'s');self.assertEqual(s['B3'].hyperlink.target,'https://perfdog.qq.com/report/real')
        self.assertIsNone(s['A3'].hyperlink);self.assertTrue(s.protection.sheet)
    def test_partial_column_move_and_duplicate_header_rejected(self):
        for change in ('header','body','duplicate','gap'):
            with self.subTest(change=change):
                self.snapshot,self.table=fixture();d=self.snapshot['sheets']['pd-source']['cellData']
                if change=='header':d[1][0],d[1][1]=d[1][1],d[1][0]
                elif change=='body':
                    for r in (2,3):d[r][0],d[r][1]=d[r][1],d[r][0]
                elif change=='duplicate':d[1][1]['custom']['pdColumn']='info:serial'
                else:
                    for cells in d.values():cells[4]=cells.pop(0)
                with self.assertRaises(ValueError):self.book()
    def test_numeric_edit_after_column_move_is_rejected(self):
        d=self.snapshot['sheets']['pd-source']['cellData']
        for cells in d.values():cells[0],cells[1]=cells[1],cells[0]
        d[2][0]['v']=999
        with self.assertRaises(ValueError):self.book()
    def test_source_rich_text_must_match_report_text(self):
        c=self.snapshot['sheets']['pd-source']['cellData'][2][0]
        c['p']={'body':{'dataStream':'0000123\r\n'}}
        self.assertEqual(self.book()['原始数据']['A3'].value,'0000123')
        c['p']['body']['dataStream']='spoof\r\n'
        with self.assertRaises(ValueError):self.book()

if __name__=='__main__':unittest.main()
