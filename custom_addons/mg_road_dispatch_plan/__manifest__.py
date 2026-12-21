{
    'name': 'MG خطة الرحلة البرية المجمّعة',
    'version': '19.0.1.0.2',
    'license': 'LGPL-3',
    'author': 'Majestic Global',
    'depends': ['mg_road_map_route', 'mg_road_native_weight', 'mg_road_purchase_trace'],
    'data': ['security/dispatch.xml', 'security/ir.model.access.csv',
             'data/dispatch_cron.xml', 'views/dispatch.xml'],
    'installable': True,
    'auto_install': False,
}
