from pathlib import Path
from apps.users.models import User

email, password = Path('/run/login.txt').read_text().splitlines()
if not User.objects.exists():
    User.objects.create_user(email, password, is_staff=True, first_name='Локальный', last_name='Оператор')
