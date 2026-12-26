from pydantic import BaseModel


class SheetSchemaBase(BaseModel):
    pass

class SheetSchema(SheetSchemaBase):
    id: str
    sheet_name: str
    sheet_index: int
    schema: dict
