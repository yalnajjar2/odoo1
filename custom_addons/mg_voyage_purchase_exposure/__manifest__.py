{
    'name': 'Majestic Voyage Purchase Exposure',
    'summary': 'Purchase commitments and posted supplier bills without double counting',
    'version': '19.0.1.0.0',
    'author': 'Majestic Global',
    'license': 'LGPL-3',
    'depends': ['mg_voyage_financial_close', 'purchase'],
    'data': ['security/access.xml', 'security/ir.model.access.csv', 'views/exposure.xml'],
    'installable': True,
    'auto_install': False,
}
