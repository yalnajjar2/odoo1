{
    'name': 'MG Maritime Leg Load Planning',
    'version': '19.0.1.0.1',
    'summary': 'See planned cargo by voyage segment and identify unmatched allocations',
    'description': 'Review the planned tonnage, allocations and distinct customers on each segment of the voyage. The peak is the highest mapped load on one segment, not the sum of cargo carried over the entire voyage. Unmatched allocations are excluded and shown for review. This is not confirmation of actual onboard cargo or approval of vessel stability.',
    'author': 'Majestic Global',
    'license': 'LGPL-3',
    'depends': ['mg_general_cargo'],
    'data': ['views/voyage.xml'],
    'installable': True,
    'auto_install': False,
}
