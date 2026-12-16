"""Synthetic FastGeo records for PC map extraction. No installed client is needed."""
from collections import Counter
from importlib.util import find_spec
import math
import os
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch


PYTHON = Path(__file__).resolve().parents[1] / 'plans/silver_city/reproduction/python'
NAMES = ['None', 'CollisionEnabled', 'ByteProperty', 'ECollisionEnabled::QueryAndPhysics',
         'CollisionProfileName', 'NameProperty', 'LevelTree', 'CollisionResponses',
         'StructProperty', 'ResponseArray', 'ArrayProperty', 'Channel', 'Pawn',
         'Response', 'ECR_Ignore', 'ECR_Overlap', 'ECR_Block', 'Camera',
         'ECollisionEnabled::PhysicsOnly']


def name(label):
    return struct.pack('<II', NAMES.index(label), 0)


def prop(label, kind, value):
    return name(label) + name(kind) + struct.pack('<iiB', 0, len(value), 0) + value


def body(channel='Pawn', response='ECR_Block', enabled='ECollisionEnabled::QueryAndPhysics'):
    item = (prop('Channel', 'NameProperty', name(channel))
            + prop('Response', 'ByteProperty', name(response)) + name('None'))
    array = prop('ResponseArray', 'ArrayProperty', struct.pack('<I', 1) + item)
    return (prop('CollisionEnabled', 'ByteProperty', name(enabled))
            + prop('CollisionProfileName', 'NameProperty', name('LevelTree'))
            + prop('CollisionResponses', 'StructProperty', array + name('None')) + name('None'))


def string(data):
    return struct.pack('<i', len(data) + 1) + data + b'\0'


def record(batch, *, asset=7, quantity=2, response='ECR_Block'):
    # +90 degrees yaw, non-uniform scale, translated component. Instance
    # translations are local, stored in row 4 of the serialized matrices.
    transform = struct.pack('<10d', 0, 0, math.sqrt(.5), math.sqrt(.5), 100, 200, 300, 2, 1, 1)
    ex = 45 if batch else 5
    extent = struct.pack('<7d', 0, 0, 5, ex, 3, 5, 50)
    world = struct.pack('<7d', 100, 200, 305, 3, 2 * ex, 5, 100)
    floats = struct.pack('<IIIfff', 1, 1, 3, .4, .5, .6)
    header = transform * 2 + extent + world + floats + bytes(62)
    assert len(header) == 346 + 3 * 4
    names = string(b'Instance_Tree_4' if batch else b'Static_Tree_4') + string(b'Actor')
    data = header + body(response=response) + bytes(286) + names + struct.pack('<4i', 2, -1, 4, asset)
    if not batch:
        return data + bytes(100)
    data += bytes(88) + struct.pack('<fIIII', .1, 64, 0, 128, quantity)
    for x in (-40, 40):
        data += struct.pack('<16d', 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, 0, 0, 1)
    return data


@unittest.skipUnless(find_spec('numpy') and find_spec('scipy'), 'Install map reproduction requirements')
class TestFastGeo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict.fromkeys(('GRAYBOX_ASSET_ROOT', 'GRAYBOX_WORK', 'GRAYBOX_NAV_SOURCE', 'GRAYBOX_RECAST_STAGE'), str(PYTHON))
        with patch.dict(os.environ, env), patch.object(sys, 'path', [str(PYTHON), *sys.path]):
            import fastgeo_components as reader
            import export_collision as collision
            import mesh_mounts
            import prepare_recast_input
            import recover_fastgeo as recovery
        cls.reader, cls.collision, cls.recovery, cls.mounts = reader, collision, recovery, mesh_mounts
        cls.stage = prepare_recast_input

    def test_only_trunk_capsules_lose_their_floor(self):
        self.assertTrue(self.stage.trunk_shape('LevelTree', 'Tree', 'SphylElems'))
        self.assertTrue(self.stage.trunk_shape('LevelLargeDecoration', 'SM_Gen_Foliage_Tree_A', 'SphylElems'))
        self.assertFalse(self.stage.trunk_shape('LevelLargeDecoration', 'SM_Gen_Flowerbed', 'BoxElems'))
        self.assertFalse(self.stage.trunk_shape('LevelBuilding', 'SM_Gen_Foliage_Tree_A', 'ChaosTriangleMesh'))
        np = self.reader.np
        points = np.array([[0,0,0],[0,0,1],[1,0,1],[1,0,0]])
        indices = np.array([[0,1,2],[0,3,2]])
        result = self.stage.blocking_faces(points, indices)
        np.testing.assert_array_equal(result, [[0,2,1],[0,3,2]])
        self.assertEqual(indices[0,1], 1)

    def test_external_mesh_mounts_and_rejected_paths(self):
        for asset, package in (
            ('Engine/Content/BasicShapes/Cube.uasset', '/engine/basicshapes/cube'),
            ('SilverPalace/Content/Test/SM_A.uasset', '/game/test/sm_a'),
            ('SilverPalace/Plugins/SPEngine/PCGToolLibrary/Content/Meshes/Base/Cube_G255.uasset',
             '/pcgtoollibrary/meshes/base/cube_g255'),
        ):
            self.assertEqual(self.mounts.asset_package(asset), package)
            self.assertEqual(self.mounts.dependency_asset(package), asset.casefold())
        for path in ('/game/../SM_A', '/engine/other/Cube', '/game/x:y/SM_A', '/game/meshes/MI_A',
                     '/pcgtoollibrary/meshes/base/../../x'):
            self.assertIsNone(self.mounts.dependency_asset(path))

    def parse(self, *records):
        self.counts = Counter()
        tail = bytes(74) + b''.join(records)
        return list(self.reader.read_components(tail, NAMES, self.counts))

    def test_union_bounds_and_asset_index(self):
        batch, single = self.parse(record(True), record(False, asset=8))
        bounds = (0, 0, 5, 5, 3, 5, 8)
        self.assertEqual((batch.mesh_index, single.mesh_index), (7, 8))
        self.assertTrue(single.matches(bounds))
        self.assertTrue(batch.matches(bounds))
        self.assertFalse(batch.matches(batch.local_bounds))
        self.assertFalse(batch.matches((0, 0, 5, 5, 3.2, 5, 8)))
        self.reader.np.testing.assert_allclose(batch.poses()[:, :3, 3], [[100, 120, 300], [100, 280, 300]])
        self.assertIsNone(single.instances)

    def test_reject_truncation_and_invalid_matrix_without_borrowing_next_record(self):
        for damaged in (record(True, quantity=3), record(True)[:-8] + struct.pack('<d', math.nan),
                        record(True)[:-8] + struct.pack('<d', 2)):
            result = self.parse(damaged, record(False, asset=9))
            self.assertEqual([r.mesh_index for r in result], [9])
            self.assertEqual(self.counts['unsupported_component_layout'], 1)

    def test_no_proximity_fallback_on_bad_world_bounds(self):
        data = bytearray(record(True))
        struct.pack_into('<d', data, 216, 110.)
        self.assertEqual(self.parse(data), [])
        self.assertEqual(self.counts['unverified_header_markers'], 1)

    def test_explicit_pawn_rules_and_other_channels(self):
        a, b, c = self.parse(record(True, response='ECR_Ignore'), record(True, response='ECR_Overlap'), record(False))
        self.assertEqual([a.exclusion, b.exclusion, c.exclusion], ['pawn_nonblocking', 'pawn_nonblocking', None])
        for data, expected in ((body('Camera', 'ECR_Ignore'), None),
                               (body(enabled='ECollisionEnabled::PhysicsOnly'), 'no_query')):
            props, _ = self.reader.tags.tagged(data, NAMES)
            self.assertEqual(self.collision.pawn_exclusion(props, NAMES, 'LevelTree'), expected)

    def test_reflected_capsule_winding_and_centimetres(self):
        np = self.reader.np
        world = np.diag([-1., 1., 1., 1.])
        world[:3, 3] = (100, 200, 300)
        geom = [('SphylElems', np.array([[0., 0., 0.], [100., 0., 0.], [0., 100., 0.]]), np.array([[0, 1, 2]]))]
        (_, coords, faces), = self.recovery.raw_geom(geom, world)
        np.testing.assert_allclose(coords, [[1, 3, -2], [0, 3, -2], [1, 3, -3]])
        np.testing.assert_array_equal(faces, [[0, 2, 1]])
