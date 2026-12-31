from fastapi import FastAPI

from routes import books, loans, members

app = FastAPI(title="Library API")
app.include_router(books.router)
app.include_router(members.router)
app.include_router(loans.router)
