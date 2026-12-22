{
    'name': 'MG Port Warehouse Receipt Evidence',
    'summary': 'Link completed native purchase receipts to external shipment cargo',
    'version': '19.0.1.0.1',
    'license': 'LGPL-3',
    'author': 'Majestic Global',
    'depends': ['mg_shipment', 'purchase_stock'],
    'data': ['security/receipt.xml', 'security/ir.model.access.csv', 'views/receipt.xml'],
    'installable': True,
    'auto_install': False,
}
