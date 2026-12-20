{
    'name': 'MG ربط مشتريات الناقل بالنقل البري',
    'summary': 'توثيق مرجع شراء خدمة النقل دون إنشاء مستندات مالية أو مخزنية',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'author': 'Majestic Global',
    'depends': ['mg_sale_address_transport', 'purchase_stock'],
    'data': ['security/purchase_trace.xml', 'security/ir.model.access.csv', 'views/purchase_trace.xml'],
    'installable': True,
    'auto_install': False,
}
