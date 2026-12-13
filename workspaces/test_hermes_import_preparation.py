"""The guest startup preparation seam; these fakes do not qualify a microVM."""



class FakeImportPreparation:
    def __init__(self, events, failure=None):
        self.events, self.failure = events, failure

    def __call__(self, base_url):
        self.events.append(('prepare', base_url))
        if self.failure is not None:
            raise self.failure
