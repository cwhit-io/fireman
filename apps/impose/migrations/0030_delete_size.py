"""Delete the retired Size model (schema only).

Option A structure is now the only print structure: Product (one per final
cut size) + derived options (CutterProfile x PaperStock, dimensions held in
denormalized columns) + ProductCategory. Every referencing FK was removed
first (cutter 0007, estimates 0007); bookmarked Size-keyed download URLs
redirect to the public products page (impose:template_pdf).
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0029_delete_impositiontemplate"),
        ("cutter", "0007_drop_cutterprofile_size_fks"),
        ("estimates", "0007_drop_paperstock_sheet_size_fk"),
    ]

    operations = [
        migrations.DeleteModel(
            name="Size",
        ),
    ]
