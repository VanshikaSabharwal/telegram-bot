"""Operator commands: `python -m app.cli seed config/demo_company.yaml`, `links`, `models`."""
import sys

from sqlalchemy import select

from app import enrollment
from app.ai import get_ai
from app.config import get_settings
from app.db import SessionLocal
from app.models import Company, Person
from app.setup import load_company


def seed(path: str) -> None:
    with SessionLocal() as session:
        company = load_company(session, path, get_ai())
        print(f"company id: {company.id}")


def links(company_id: str) -> None:
    with SessionLocal() as session:
        if session.get(Company, company_id) is None:
            sys.exit("unknown company")
        for person in session.scalars(select(Person).where(
            Person.company_id == company_id, Person.status == "invited"
        )):
            print(f"{person.name}: {enrollment.create_link(session, person)}")
        session.commit()


def models() -> None:
    from google import genai
    client = genai.Client(api_key=get_settings().gemini_api_key)
    for model in client.models.list():
        print(model.name)


if __name__ == "__main__":
    commands = {"seed": seed, "links": links, "models": models}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit("usage: python -m app.cli seed <yaml> | links <company_id> | models")
    commands[sys.argv[1]](*sys.argv[2:])
