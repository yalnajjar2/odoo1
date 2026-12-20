{
    'name': 'MG-MMS ربط خزانات الوقود بالمخزون',
    'version': '19.0.9.3.1',
    'author': 'Majestic Global',
    'license': 'LGPL-3',
    'depends': ['mg_bunker', 'stock'],
    'data': ['security/ir.model.access.csv', 'security/movement_rules.xml', 'views/bunker_tank_views.xml', 'views/movement_views.xml', 'views/reconciliation_views.xml'],
    'installable': True,
    'auto_install': False,
}
