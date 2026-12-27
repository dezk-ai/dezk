"""Unit tests for expanded lenient tool argument coercion in workspaces/model_protocol.py."""
import math
import unittest

from workspaces.model_protocol import EXACT_FLOAT_INT_LIMIT, coerced_arguments


class LenientToolArgCoercionTest(unittest.TestCase):
    def test_existing_string_coercions_preserved(self):
        schema = {
            'properties': {
                'command': {'type': 'array', 'items': {'type': 'string'}},
                'port': {'type': 'integer'},
                'ratio': {'type': 'number'},
                'owner_only': {'type': 'boolean'},
                'meta': {'type': 'object'},
            }
        }
        raw = {
            'command': '["python3", "app.py"]',
            'port': '8795',
            'ratio': '0.25',
            'owner_only': 'true',
            'meta': '{"env": "dev"}',
        }
        out = coerced_arguments(raw, schema)
        self.assertEqual(out['command'], ['python3', 'app.py'])
        self.assertEqual(out['port'], 8795)
        self.assertEqual(out['ratio'], 0.25)
        self.assertIs(out['owner_only'], True)
        self.assertEqual(out['meta'], {'env': 'dev'})
        # Input dict is never mutated.
        self.assertEqual(raw['port'], '8795')
        self.assertEqual(raw['owner_only'], 'true')

    def test_whole_float_to_int_and_guards(self):
        schema = {'properties': {'port': {'type': 'integer'}}}
        self.assertEqual(coerced_arguments({'port': 8000.0}, schema)['port'], 8000)
        self.assertIs(type(coerced_arguments({'port': 8000.0}, schema)['port']), int)
        self.assertEqual(coerced_arguments({'port': -5.0}, schema)['port'], -5)
        self.assertEqual(coerced_arguments({'port': '8000.00'}, schema)['port'], 8000)
        # Non-integer float, NaN, Inf, > 2^53, and bool are untouched.
        for bad in (8000.5, math.nan, math.inf, -math.inf, float(EXACT_FLOAT_INT_LIMIT + 2), True, False):
            with self.subTest(value=bad):
                out = coerced_arguments({'port': bad}, schema)['port']
                if isinstance(bad, float) and math.isnan(bad):
                    self.assertTrue(math.isnan(out))
                else:
                    self.assertIs(out, bad)

    def test_lenient_booleans(self):
        schema = {'properties': {'flag': {'type': 'boolean'}}}
        for truthy in ('True', ' true ', 'yes', 'YES', '1', 1):
            self.assertIs(coerced_arguments({'flag': truthy}, schema)['flag'], True)
        for falsy in ('FALSE', ' false ', 'no', 'NO', '0', 0):
            self.assertIs(coerced_arguments({'flag': falsy}, schema)['flag'], False)
        for untouched in ('maybe', '', 2, -1):
            self.assertIs(coerced_arguments({'flag': untouched}, schema)['flag'], untouched)

    def test_scalar_string_to_single_element_string_array(self):
        schema = {'properties': {'queries': {'type': 'array', 'items': {'type': 'string'}}}}
        self.assertEqual(coerced_arguments({'queries': 'browser'}, schema)['queries'], ['browser'])
        self.assertEqual(
            coerced_arguments({'queries': '["a", "b"]'}, schema)['queries'],
            ['a', 'b'],
        )
        # Malformed JSON array stays untouched.
        self.assertEqual(coerced_arguments({'queries': '["a",'}, schema)['queries'], '["a",')
        # JSON object string is not wrapped as a single-element string array.
        self.assertEqual(coerced_arguments({'queries': '{"a": 1}'}, schema)['queries'], '{"a": 1}')

    def test_nullable_union_schemas(self):
        schema = {
            'properties': {
                'port': {'type': ['integer', 'null']},
                'enabled': {'anyOf': [{'type': 'boolean'}, {'type': 'null'}]},
                'count': {'oneOf': [{'type': 'null'}, {'type': 'integer'}]},
            }
        }
        out = coerced_arguments({'port': '8080', 'enabled': 'yes', 'count': 3.0}, schema)
        self.assertEqual(out, {'port': 8080, 'enabled': True, 'count': 3})
        out_none = coerced_arguments({'port': None, 'enabled': None, 'count': None}, schema)
        self.assertEqual(out_none, {'port': None, 'enabled': None, 'count': None})

    def test_recursive_coercion_and_depth_bound(self):
        schema = {
            'properties': {
                'cfg': {
                    'type': 'object',
                    'properties': {
                        'retries': {'type': 'integer'},
                        'tags': {'type': 'array', 'items': {'type': 'string'}},
                        'limits': {'type': 'array', 'items': {'type': 'integer'}},
                    },
                }
            }
        }
        raw = {'cfg': '{"retries": "3", "tags": "web", "limits": ["10", 20.0]}'}
        out = coerced_arguments(raw, schema)
        self.assertEqual(out['cfg'], {'retries': 3, 'tags': ['web'], 'limits': [10, 20]})

        # Build a schema deeper than _MAX_COERCE_DEPTH (4): leaf at depth 5 stays uncoerced.
        deep_schema = {'type': 'integer'}
        deep_val = '99'
        for _ in range(6):
            deep_schema = {'type': 'object', 'properties': {'n': deep_schema}}
            deep_val = {'n': deep_val}
        result = coerced_arguments({'n': deep_val['n']}, {'properties': {'n': deep_schema['properties']['n']}})
        leaf = result['n']
        for _ in range(5):
            leaf = leaf['n']
        self.assertEqual(leaf, '99')


if __name__ == '__main__':
    unittest.main()
