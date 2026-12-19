from typing import Annotated

from pydantic import AfterValidator, StringConstraints

from src.security.passwords import password_policy

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Password = Annotated[str, StringConstraints(min_length=12, max_length=128),
                     AfterValidator(password_policy)]
