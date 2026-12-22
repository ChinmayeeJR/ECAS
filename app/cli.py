import click

from .extensions import db


def register_cli(app):
    @app.cli.command("init-db")
    def init_db():
        """Create all tables and the default roles/admin account."""
        from .seed import create_admin
        db.create_all()
        create_admin()
        db.session.commit()
        click.echo("Database initialised. Admin login: admin / Admin@123")

    @app.cli.command("reset-db")
    @click.option("--yes", is_flag=True, help="Confirm dropping every table.")
    def reset_db(yes):
        """Drop and recreate every table (destructive)."""
        if not yes:
            click.echo("Refusing to drop data without --yes.")
            return
        db.drop_all()
        db.create_all()
        click.echo("Database recreated (empty).")

    @app.cli.command("seed-demo")
    @click.option("--no-schedule", is_flag=True, help="Do not pre-generate/publish the first session.")
    def seed_demo_cmd(no_schedule):
        """Reset the database and load the realistic demonstration dataset."""
        from .seed import seed_demo
        db.drop_all()
        db.create_all()
        seed_demo(with_schedule=not no_schedule, verbose=click.echo)
        click.echo("Demo ready. Logins: admin/Admin@123 | faculty CSF01/Faculty@123 | student 1EC25CS001/Student@123")

    @app.cli.command("create-admin")
    @click.argument("username")
    @click.password_option()
    def create_admin_cmd(username, password):
        """Create or reset an administrator account."""
        from .seed import create_admin
        create_admin(username, password)
        db.session.commit()
        click.echo(f"Administrator '{username}' ready.")
