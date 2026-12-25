"""Minimal fake of google.cloud.storage with real generation / precondition semantics (create-only, if-generation-match)."""


class PreconditionFailed(Exception):
    pass


class Blob:
    def __init__(self, bk, name):
        self.bk, self.name, self.generation = bk, name, None

    def exists(self):
        return self.name in self.bk.objs

    def reload(self):
        self.generation = self.bk.objs[self.name][1]

    def _check(self, if_generation_match):
        cur = self.bk.objs.get(self.name, (None, 0))[1]
        if if_generation_match is not None and cur != if_generation_match:
            raise PreconditionFailed(f"412 Precondition failed for {self.name}")

    def download_as_bytes(self, if_generation_match=None):
        self._check(if_generation_match)
        return self.bk.objs[self.name][0]

    def download_to_filename(self, p, if_generation_match=None):
        self._check(if_generation_match)
        open(p, "wb").write(self.bk.objs[self.name][0])

    def upload_from_filename(self, p, if_generation_match=None):
        self._put(open(p, "rb").read(), if_generation_match)

    def upload_from_string(self, s, if_generation_match=None):
        self._put(s.encode() if isinstance(s, str) else s, if_generation_match)

    def _put(self, data, if_generation_match):
        if self.bk.fail_on and self.bk.fail_on in self.name:
            raise RuntimeError(f"simulated failure writing {self.name}")
        self._check(if_generation_match)
        self.bk.gen += 1
        self.bk.objs[self.name] = (data, self.bk.gen)


class Bucket:
    def __init__(self):
        self.objs, self.gen, self.fail_on = {}, 0, None

    def blob(self, name):
        return Blob(self, name)


class Client:
    def __init__(self):
        self.bk = Bucket()

    def bucket(self, name):
        return self.bk
