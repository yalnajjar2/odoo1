{
    'name': 'MG Internal Journey Workspace',
    'version': '19.0.1.0.0',
    'author': 'Majestic Global',
    'license': 'LGPL-3',
    'depends': ['mg_internal_trip_execution', 'mg_internal_map_provenance'],
    'data': ['views/workspace.xml'],
    'assets': {'web.assets_backend': ['mg_internal_journey_workspace/static/src/scss/workspace.scss']},
    'installable': True,
    'auto_install': False,
}
