{
    'name': 'Majestic Global Maritime',
    'version': '19.0.1.0.0',
    'summary': 'Owned fleet, voyage planning and original voyage evidence',
    'license': 'LGPL-3',
    'author': 'Majestic Global',
    'category': 'Operations/Maritime',
    'depends': [
        'mg_maritime_suite', 'mg_voyage_leg_load_plan', 'mg_port_agency',
        'mg_bunker', 'mg_marine_pms', 'mg_marine_supply', 'mg_crew',
        'mg_crew_work_rest', 'mg_container',
        'mg_safety_closure_evidence', 'mg_marine_compliance_register',
        'mg_marine_insurance_register', 'mg_marine_environment_plan',
    ],
    'data': ['views/voyage.xml'],
    'application': True,
    'auto_install': False,
    'installable': True,
}
