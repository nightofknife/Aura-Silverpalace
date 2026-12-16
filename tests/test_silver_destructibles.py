"""Offline PC destructible placement tests, using synthetic data only."""
from importlib.util import find_spec
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PYTHON = Path(__file__).resolve().parents[1] / 'plans/silver_city/reproduction/python'


def number(value):
    return bytes([value]) if value < 128 else bytes([128 | value & 127]) + number(value >> 7)


def prop(index, value):
    if isinstance(value, int):
        return number(index << 3) + number(value)
    return number(index << 3 | 2) + number(len(value)) + value


def vector(*values):
    return b''.join(prop(1, str(x).encode()) for x in values)


def sheet(*rows, groups=False):
    message = b'C_DOGroupSheet' if groups else b'C_DOInstanceSheetName'
    return prop(1, b'message ' + message + b'{}') + prop(2, b''.join(prop(1, row) for row in rows))


def instance(ident, xyz=(400, 500, 600), yaw=90):
    return (prop(1, ident) + prop(2, vector('FVector', *xyz)) + prop(3, vector('FRotator', 0, yaw, 0))
            + prop(4, 1030) + prop(5, 1030) + prop(6, 1030) + prop(7, 0))


@unittest.skipUnless(find_spec('numpy') and find_spec('scipy'), 'Install map reproduction requirements')
class TestDestructibleCollision(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict.fromkeys(('GRAYBOX_ASSET_ROOT', 'GRAYBOX_WORK', 'GRAYBOX_NAV_SOURCE'), str(PYTHON))
        with patch.dict(os.environ, env), patch.object(sys, 'path', [str(PYTHON), *sys.path]):
            import destructible_collision as reader
            import numpy as np
        cls.reader, cls.np = reader, np

    def test_world_membership_and_absolute_group_children(self):
        r = self.reader
        parent = 1001411045000
        group = (prop(1, parent) + prop(2, vector('FVector', 10000, 7000, -500))
                 + prop(3, vector('FRotator', 0, 60, 0)) + prop(4, parent+1) + prop(4, parent+2))
        groups = r.records(sheet(group, groups=True), groups=True)
        instances = r.records(sheet(*(instance(parent+i) for i in (1, 2, 3, 4))), groups=False)
        worlds = [{'instanceIds': [parent, parent+3]}]
        cell = {'instanceBySystemMap': {r.MODE: {'instanceIds': [parent+3, parent]}}}
        parts = [{'streamingCells': [cell], 'nonStreamingCells': [], 'bIsDynamic': False}]
        ids = r.membership(worlds, parts)
        rows = r.expand(ids, groups, instances)
        self.assertEqual([row['id'] for row in rows], [parent+1, parent+2, parent+3])
        self.assertEqual([row['parent'] for row in rows], [parent, parent, parent+3])
        points = self.np.array([[0., 0., 0.], [220., 0., 0.], [0., 0., 98.]])
        parts = [(points, self.np.array([[0, 1, 2]]))]
        layer = ({'instances': rows}, {1030: parts})
        shapes = list(r.shapes(layer, 123))
        self.np.testing.assert_allclose(shapes[0][0], [[400,500,600], [400,720,600], [400,500,698]])
        self.assertEqual([row['first_triangle'] for row in rows], [123, 124, 125])
        self.assertEqual(rows[-1]['end_triangle'], 126)
        # The same child must never be baked twice as both a group member and a standalone object.
        with self.assertRaises(ValueError):
            r.expand({parent, parent+1}, groups, instances)
        with self.assertRaises(ValueError):
            r.expand({parent}, groups, {})

    def test_slope_and_multiple_hulls(self):
        r = self.reader
        rows = [dict(id=1, template=5, xyz_cm=(1, 2, 3), rotation_deg=(30, 90, 0)),
                dict(id=2, template=6)]
        hull = self.np.array([[220., 0., 0.]]), self.np.zeros((12, 3), dtype=int)
        layer = ({'instances': rows}, {5: [hull, hull], 6: []})
        result = list(r.shapes(layer, 20))
        self.np.testing.assert_allclose(result[0][0], [[1, 2+110*math.sqrt(3), 113]])
        self.assertEqual(rows[0]['end_triangle'], 44)
        self.assertNotIn('first_triangle', rows[1])

    def test_reject_unresolved_data_and_conditions(self):
        r = self.reader
        with self.assertRaises(ValueError):
            r.records(sheet(instance(42), instance(42)), groups=False)
        with self.assertRaises(ValueError):
            r.records(sheet(instance(42, xyz=(0, 'nan', 0))), groups=False)
        with self.assertRaises(ValueError):
            r.records(sheet(instance(42)), groups=True)
        with self.assertRaises(ValueError):
            r.vector(vector('FRotator', 0, 1, 2), b'FVector')
        for options in (((101, 101, 102), 0), ((101, 101, 101), 9)):
            with self.assertRaises(ValueError):
                r.expand({42}, {}, {42: ((0,0,0), (0,0,0), *options)})
        cell = {'instanceBySystemMap': {r.MODE: {'instanceIds': [42]}}}
        parts = [{'streamingCells': [], 'nonStreamingCells': [cell], 'bIsDynamic': False}]
        with self.assertRaises(ValueError):
            r.membership([{'instanceIds': [43]}], parts)
        cell['instanceBySystemMap'][r.MODE]['instanceEnvFilterMap'] = {'42': 5}
        with self.assertRaises(ValueError):
            r.membership([{'instanceIds': [42]}], parts)

    def test_legacy_snapshot_and_partial_explicit_input(self):
        r = self.reader
        with tempfile.TemporaryDirectory() as temp, patch.object(r, 'ROOT', Path(temp)), patch.dict(os.environ):
            os.environ.pop('GRAYBOX_DESTRUCTIBLE_ROOT', None)
            self.assertIsNone(r.load_layer())
            os.environ['GRAYBOX_DESTRUCTIBLE_ROOT'] = temp
            with self.assertRaises(ValueError):
                r.load_layer()
