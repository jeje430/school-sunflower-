import os
from django.core.wsgi import get_wsgi_application
from django.core.management import call_command

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.production')

application = get_wsgi_application()

# تشغيل الـ migrate تلقائياً على سيرفر Vercel السحابي
try:
    call_command('migrate', interactive=False)
except Exception as e:
    print(f"Migrate status: {e}")

# إنشاء حساب المدير تلقائياً إذا مش موجود
try:
    from django.contrib.auth import get_user_model
    User = get_user_model()
    if not User.objects.filter(is_superuser=True).exists():
        admin_user = User()
        if hasattr(admin_user, 'username'):
            admin_user.username = 'admin'
        if hasattr(admin_user, 'email'):
            admin_user.email = 'hokokoo232.com'
        admin_user.set_password('Admin123456')
        admin_user.is_superuser = True
        admin_user.is_staff = True
        # إذا كان الموديل يحتاج role للمدرسة
        if hasattr(admin_user, 'role'):
            admin_user.role = 'admin'
        admin_user.save()
except Exception as e:
    print(f"Admin create status: {e}")

app = application