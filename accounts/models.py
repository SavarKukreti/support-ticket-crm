from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        AGENT = "agent", "Agent"
        CUSTOMER = "customer", "Customer"

    role = models.CharField(max_length=16, choices=Role.choices, default=Role.CUSTOMER, db_index=True)

    @property
    def is_admin_role(self) -> bool:
        return self.role == self.Role.ADMIN or self.is_superuser

    @property
    def is_agent_role(self) -> bool:
        return self.role == self.Role.AGENT

    @property
    def is_staff_role(self) -> bool:
        """Agents and admins work tickets; customers only raise them."""
        return self.is_admin_role or self.is_agent_role

    @property
    def is_customer_role(self) -> bool:
        return not self.is_staff_role

    def __str__(self) -> str:
        return self.get_full_name() or self.username
