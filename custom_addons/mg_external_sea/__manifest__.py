{
    'name': 'MG External Sea Freight',
    'version': '19.0.1.0.0',
    'summary': 'Versioned bookings and shipped evidence on native MG shipment legs',
    'category': 'Operations/Logistics',
    'author': 'MG Logistics',
    'license': 'LGPL-3',
    'depends': ['mg_shipment'],
    'data': ['security/ir.model.access.csv', 'security/rules.xml', 'views/external_sea.xml'],
    'installable': True,
}
