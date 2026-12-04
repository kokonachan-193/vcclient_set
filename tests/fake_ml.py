"""Minimal numpy-backed stand-ins for torch and faiss, used only by tests."""
import pickle
import sys
import types

import numpy as np


class Tensor:
    def __init__(self, array):
        self.a = np.asarray(array)

    @property
    def shape(self):
        return self.a.shape

    @property
    def dtype(self):
        return self.a.dtype

    def numel(self):
        return int(self.a.size)

    def float(self):
        return Tensor(self.a.astype(np.float32))

    def to(self, dtype):
        return Tensor(self.a.astype(dtype))

    def __mul__(self, k):
        return Tensor(self.a * k)

    __rmul__ = __mul__

    def __add__(self, other):
        return Tensor(self.a + (other.a if isinstance(other, Tensor) else other))


def make_torch():
    torch = types.ModuleType("torch")

    def save(obj, path):
        with open(path, "wb") as f:
            pickle.dump(obj, f)

    def load(path, map_location=None, weights_only=False):
        assert weights_only is True, "VoiceCraft must always load with weights_only=True"
        with open(path, "rb") as f:
            data = f.read()
        if data.startswith(b"UNSAFE"):
            raise RuntimeError("Weights only load failed: unsupported global")
        return pickle.loads(data)

    torch.save, torch.load, torch.Tensor = save, load, Tensor
    return torch


class FakeIndex:
    def __init__(self, d, vectors=None, nlist=1):
        self.d = d
        self.vectors = np.zeros((0, d), dtype="float32") if vectors is None else np.asarray(vectors, dtype="float32")
        self.nlist = nlist
        self.nprobe = 1
        self.direct_map = False

    @property
    def ntotal(self):
        return len(self.vectors)

    def make_direct_map(self):
        self.direct_map = True

    def reconstruct_n(self, start, n):
        assert self.direct_map, "make_direct_map() must be called before reconstruct_n()"
        return self.vectors[start:start + n]

    def train(self, x):
        pass

    def add(self, x):
        self.vectors = np.vstack([self.vectors, np.asarray(x, dtype="float32")])


class Kmeans:
    def __init__(self, d, k, niter=20, seed=1234, verbose=False):
        self.d, self.k, self.seed = d, k, seed
        self.centroids = None

    def train(self, x):
        rng = np.random.default_rng(self.seed)
        self.centroids = x[rng.choice(len(x), self.k, replace=False)]


def make_faiss():
    faiss = types.ModuleType("faiss")

    def write_index(index, path):
        with open(path, "wb") as f:
            pickle.dump({"d": index.d, "v": index.vectors, "nlist": index.nlist}, f)

    def read_index(path):
        with open(path, "rb") as f:
            data = pickle.load(f)
        return FakeIndex(data["d"], data["v"], data["nlist"])

    def index_factory(d, spec):
        nlist = int(spec.split(",")[0].replace("IVF", ""))
        return FakeIndex(d, nlist=nlist)

    faiss.write_index, faiss.read_index, faiss.index_factory = write_index, read_index, index_factory
    faiss.extract_index_ivf = lambda index: index
    faiss.Kmeans = Kmeans
    return faiss


def install():
    sys.modules["torch"] = make_torch()
    sys.modules["faiss"] = make_faiss()


def uninstall():
    sys.modules.pop("torch", None)
    sys.modules.pop("faiss", None)


def rvc_checkpoint(seed=0, sr="40k", f0=1, version="v2", speakers=1, dtype=np.float16):
    rng = np.random.default_rng(seed)
    weight = {
        "enc_p.emb_phone.weight": Tensor(rng.normal(size=(192, 768)).astype(dtype)),
        "dec.conv_pre.weight": Tensor(rng.normal(size=(512, 192, 7)).astype(dtype)),
        "emb_g.weight": Tensor(rng.normal(size=(speakers, 256)).astype(dtype)),
    }
    return {"weight": weight, "config": [1025, 32, 192], "info": "trained", "sr": sr, "f0": f0, "version": version}
