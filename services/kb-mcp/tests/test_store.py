import sys
from pathlib import Path
from types import SimpleNamespace

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import store
from qdrant_client.models import Distance


class FakeClient:
    def __init__(self, points=0, dense_size=1024, sparse=True):
        self.info = SimpleNamespace(
            points_count=points,
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors={
                        "dense": SimpleNamespace(
                            size=dense_size, distance=Distance.COSINE
                        )
                    },
                    sparse_vectors={"sparse": object()} if sparse else {},
                )
            ),
        )

    def collection_exists(self, collection):
        return True

    def get_collection(self, collection):
        return self.info


def test_geometry_accepts_current_schema():
    store._validate_collection_geometry(FakeClient().info)


def test_geometry_rejects_wrong_dimension():
    try:
        store._validate_collection_geometry(FakeClient(dense_size=768).info)
    except store.SchemaMismatchError:
        return
    raise AssertionError("wrong dimension was accepted")


def test_geometry_rejects_missing_sparse():
    try:
        store._validate_collection_geometry(FakeClient(sparse=False).info)
    except store.SchemaMismatchError:
        return
    raise AssertionError("missing sparse vector was accepted")
