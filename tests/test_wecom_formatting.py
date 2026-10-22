import unittest

from integrations.wecom.formatting import format_result


class DisplayNameTests(unittest.TestCase):
    def test_grouping_dimension_uses_chinese_name(self):
        result = {
            'data': {'fields': ['location', 'org_name', 'count'], 'data': [
                {'location': '香港', 'org_name': '广州公司', 'count': 4.5}]},
            'chart': {'axis': {
                'x': {'value': 'location', 'name': '注册地'},
                'y': [{'value': 'count', 'name': '注册数量'}],
                'series': {'value': 'org_name', 'name': '机构'},
            }},
        }
        text = format_result(result)
        self.assertIn('机构：广州公司', text)
        self.assertIn('注册数量：4.5', text)
        self.assertNotIn('org', text)

    def test_table_columns_and_flat_axes(self):
        for chart in [
            {'type': 'table', 'columns': [{'value': 'org_name', 'name': '所属机构'}]},
            {'axis': [{'type': 'series', 'value': 'org_name', 'name': '所属机构'}]},
            {'axis': {'series': [{'value': 'org_name', 'name': '所属机构'}]}},
            {'axis': {'y': {'value': 'org_name', 'name': '所属机构'}}},
        ]:
            with self.subTest(chart=chart):
                text = format_result({'data': {'data': [{'org_name': '广州公司'}]}, 'chart': chart})
                self.assertIn('所属机构：广州公司', text)
                self.assertNotIn('org', text)
