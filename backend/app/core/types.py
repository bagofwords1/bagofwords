import sqlalchemy


def get_uuid_column():
    return sqlalchemy.String(36)