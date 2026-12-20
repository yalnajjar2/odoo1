import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

# Internal codes, not UN/LOCODE.
LAND = {
    'HUD': ('مدينة الحديدة', 'city', ['الحديدة', 'Al Hudaydah', 'Hodeidah']),
    'ADN': ('مدينة عدن', 'city', ['عدن', 'Aden']),
    'ADN-LOCAL': ('التوزيع داخل مدينة عدن', 'city', ['داخل عدن']),
    'SAA-GOV': ('محافظة صنعاء', 'mg_governorate', []),
    'AMANAH': ('أمانة العاصمة', 'mg_governorate', ['أمانة العاصمة صنعاء']),
    'DHAMAR': ('ذمار', 'mg_governorate', []),
    'IBB': ('إب', 'mg_governorate', []),
    'RADAA': ('رداع', 'city', []),
    'BAYDA': ('البيضاء', 'mg_governorate', []),
    'SADAH': ('صعدة', 'mg_governorate', []),
    'HAJJAH': ('حجة', 'mg_governorate', []),
    'AMRAN': ('عمران', 'mg_governorate', []),
    'MAHWIT': ('المحويت', 'mg_governorate', []),
    'BAJIL': ('باجل', 'city', []),
    'DHALI': ('الضالع', 'mg_governorate', []),
    'TAIZ': ('تعز', 'mg_governorate', []),
    'LAHJ': ('لحج', 'mg_governorate', []),
    'ABYAN': ('أبين', 'mg_governorate', []),
    'SHABWA': ('شبوة', 'mg_governorate', []),
    'MARIB': ('مأرب', 'mg_governorate', []),
    'HADRAMOUT': ('حضرموت', 'mg_governorate', []),
    'MAHRAH': ('المهرة', 'mg_governorate', []),
    'JAWF': ('الجوف', 'mg_governorate', []),
}
ROAD = {
    'HUD': ('SAA-GOV', 'AMANAH', 'DHAMAR', 'IBB', 'RADAA', 'BAYDA', 'SADAH', 'HAJJAH', 'AMRAN', 'MAHWIT', 'BAJIL', 'DHALI', 'TAIZ'),
    'ADN': ('ADN-LOCAL', 'LAHJ', 'TAIZ', 'ABYAN', 'SHABWA', 'MARIB', 'HADRAMOUT', 'MAHRAH',
            'DHALI', 'IBB', 'BAYDA', 'DHAMAR', 'SAA-GOV', 'AMANAH', 'JAWF'),
}
# Geographic references only. Never infer service, timetables, or ability to accept cargo.
PORTS = {
    'ADN': ('ميناء عدن', ('عدن', 'Aden'), False),
    'HUD': ('ميناء الحديدة', ('الحديدة', 'Hodeidah', 'Al Hudaydah'), False),
    'MOKHA': ('ميناء المخا', ('المخا', 'Mocha', 'Mokha'), False),
    'MUKALLA': ('ميناء المكلا', ('المكلا', 'Mukalla'), False),
    'NISHTUN': ('ميناء نشطون', ('نشطون', 'Nishtun', 'Nashton'), False),
    'SALEEF': ('ميناء الصليف', ('الصليف', 'Salif', 'Saleef'), False),
    'SOCOTRA': ('ميناء سقطرى (حولاف)', ('ميناء سقطرى', 'حولاف', 'Socotra'), False),
    'RAS-ISA': ('محطة رأس عيسى البحرية', ('ميناء رأس عيسى', 'رأس عيسى', 'Ras Isa'), True),
    'DABBA': ('ميناء الضبة (الشحر)', ('ميناء الضبة', 'الضبة', 'Al Dhabba'), True),
    'BALHAF': ('ميناء بلحاف', ('بلحاف', 'Balhaf'), True),
    'BIR-ALI': ('ميناء بئر علي', ('بئر علي', 'Bir Ali'), False),
    'RADHUM': ('ميناء رضوم', ('رضوم', 'Radhum', 'Rudum'), False),
    'KHAWKHAH': ('ميناء الخوخة', ('الخوخة', 'Al Khawkhah'), False),
    'LUHAYYAH': ('ميناء اللحية', ('اللحية', 'Al Lahiya'), False),
    'MIDI': ('ميناء ميدي', ('ميدي', 'Midi'), False),
}


def _norm(text):
    text = (text or '').lower().translate(str.maketrans('أإآىة','ااايه'))
    return re.sub(r'[^\w]+', '', text)


class YemenLocation(models.Model):
    _inherit = 'mg.location'
    kind = fields.Selection(selection_add=[('mg_governorate', 'محافظة / نطاق خدمة')],
                            ondelete={'mg_governorate': 'set default'})


class MaritimeLane(models.Model):
    _name = 'mg.maritime.lane'
    _description = 'مسار الشحن البحري المرجعي'
    _inherit = 'mg.company.mixin'
    _order = 'origin_country_id, destination_id, id'

    name = fields.Char(string='المسار', required=True, translate=True)
    origin_country_id = fields.Many2one('res.country', string='بلد الانطلاق', required=True, ondelete='restrict')
    destination_id = fields.Many2one('mg.location', string='ميناء الوصول', required=True, check_company=True, ondelete='restrict',
                                     domain="[('kind', 'in', ['port', 'terminal'])]")
    specialized_terminal = fields.Boolean(string='محطة متخصصة', default=False)
    active = fields.Boolean(default=True)
    _country_port_unique = models.Constraint('UNIQUE(company_id, origin_country_id, destination_id)', 'مسار بلد الانطلاق إلى هذا الميناء موجود بالفعل.')

    @api.constrains('destination_id')
    def _check_destination(self):
        for row in self:
            if row.destination_id.kind not in ('port', 'terminal'):
                raise ValidationError(_('اختر ميناءً أو محطة بحرية بوصفها وجهة للمسار.'))


class YemenRouteSetup(models.TransientModel):
    _name = 'mg.yemen.route.setup'
    _description = 'تهيئة دليل المسارات اليمنية'
    result = fields.Text(string='النتيجة', readonly=True)

    def action_apply(self):
        self.ensure_one()
        if not all(self.env.user.has_group(g) for g in (
            'mg_logistics_core.group_logistics_manager', 'mg_land_transport.group_transport_manager',
        )):
            raise AccessError(_('يلزم دور مدير اللوجستيات ومدير النقل البري.'))
        company = self.env.company
        company.lock_for_update(allow_referencing=True)
        lang = 'ar_001' if self.env['res.lang']._get_data(code='ar_001') else self.env.lang
        locations = self.env['mg.location'].with_context(active_test=False, lang=lang)
        roads = self.env['mg.transport.route'].with_context(active_test=False)
        seas = self.env['mg.maritime.lane'].with_context(active_test=False)
        countries = self.env['res.country']
        yemen = countries.search([('code', '=', 'YE')], limit=1)
        origins = [(countries.search([('code', '=', code)], limit=1), label)
                   for code, label in (('TR', 'تركيا'), ('MY', 'ماليزيا'))]
        if not yemen or not all(country for country, _label in origins):
            raise ValidationError(_('تعذر العثور على سجلات البلدان القياسية.'))
        scope = [('company_id', '=', company.id), ('country_id', '=', yemen.id)]
        candidates = locations.search(scope)
        originals = candidates.with_context(lang=None)
        by_key = {rec.code: rec for rec in candidates}
        counts = dict(locations=0, road=0, sea=0, preserved=0)
        skipped = []

        def point(key, name, kind, aliases, compatible):
            found = by_key.get(key)
            if found:
                if found.kind not in compatible or not found.active:
                    skipped.append(name)
                    return locations.browse()
                return found
            keys = {_norm(x) for x in (name, *aliases)}
            matches = candidates.filtered(lambda rec: rec.kind in compatible and (
                _norm(rec.name) in keys or _norm(originals.browse(rec.id).name) in keys
            ))
            if len(matches) > 1 or (matches and not matches.active):
                skipped.append(name)
                return locations.browse()
            if matches:
                return matches
            result = locations.with_context(lang=None).create({
                'company_id': company.id, 'country_id': yemen.id, 'code': key, 'name': name, 'kind': kind})
            counts['locations'] += 1
            return result

        land = {key: point('MG-YE-R-' + key, name, kind, aliases, {kind})
                for key, (name, kind, aliases) in LAND.items()}
        for source, destinations in ROAD.items():
            for key in destinations:
                if not land[source] or not land[key]:
                    continue
                road_name = '%s ← %s' % (LAND[key][0], LAND[source][0])
                domain = [('company_id', '=', company.id), ('origin_id', '=', land[source].id), ('destination_id', '=', land[key].id)]
                if roads.search_count(domain, limit=1):
                    counts['preserved'] += 1
                    continue
                roads.create(dict(company_id=company.id, name=road_name, origin_id=land[source].id, destination_id=land[key].id))
                counts['road'] += 1
        for key, (name, aliases, special) in PORTS.items():
            port = point('MG-YE-P-' + key, name, 'terminal' if special else 'port', aliases, {'port', 'terminal'})
            if not port:
                continue
            for origin, label in origins:
                if seas.search_count([('company_id', '=', company.id), ('origin_country_id', '=', origin.id),
                                      ('destination_id', '=', port.id)], limit=1):
                    counts['preserved'] += 1
                    continue
                seas.create(dict(company_id=company.id, name='%s ← %s' % (name, label), origin_country_id=origin.id,
                                 destination_id=port.id, specialized_terminal=special))
                counts['sea'] += 1
        self.result = (_('الشركة: %(company)s\nمواقع جديدة: %(locations)s\nمسارات برية جديدة: %(road)s\nمسارات بحرية جديدة: %(sea)s\nمسارات موجودة لم تُعدّل: %(preserved)s',
                          company=company.display_name, **counts)
                       + ('\n' + _('مواقع تحتاج مراجعة: %s') % '، '.join(skipped) if skipped else ''))
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new', 'view_id': self.env.ref('mg_yemen_route_catalog.setup_form').id}
