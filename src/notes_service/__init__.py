import os


def main() -> None:
    import uvicorn

    uvicorn.run(
        "notes_service.app:create_app",
        factory=True,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8765")),
    )
