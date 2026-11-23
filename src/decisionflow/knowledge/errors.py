"""Controlled document failures shared by the API, worker and isolated parser."""


class DocumentError(ValueError):
    def __init__(self, category: str, status: int = 422) -> None:
        super().__init__(category)
        self.category, self.status = category, status
