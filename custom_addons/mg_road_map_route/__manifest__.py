{
    'name': 'MG المسار الآلي حسب عناوين التحميل والتسليم',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'author': 'Majestic Global',
    'depends': ['mg_sale_address_transport'],
    'external_dependencies': {'python': ['requests', 'pycountry']},
    'data': ['data/route_cron.xml', 'views/route.xml'],
    'installable': True,
    'auto_install': False,
}
