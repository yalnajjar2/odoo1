from collections import defaultdict
from math import isfinite

from odoo import api, fields, models
from odoo.exceptions import AccessError


def project(legs, cargo, start, finish):
    """Project explicit sea segments onto a continuous ordered itinerary.

    Returns no load for an invalid itinerary and counts, but does not guess,
    any cargo with no unique boarding/discharge occurrence.
    """
    if (not legs or legs[0][0] != start or legs[-1][1] != finish
            or any(a[1] != b[0] or a[3] > b[2] for a, b in zip(legs, legs[1:]))
            or any(a == b or begin >= end for a, b, begin, end in legs)):
        return False, [], len(cargo)
    calls = [legs[0][0], *[leg[1] for leg in legs]]
    by_port = defaultdict(list)
    for idx, port in enumerate(calls):
        by_port[port].append(idx)
    stages = [dict(weight=0.0, items=0, parties=set()) for _ in legs]
    unresolved = 0
    for sea_segments, weight, customer in cargo:
        if len(sea_segments) != 1 or not isfinite(weight) or weight <= 0:
            unresolved += 1
            continue
        origin, destination = sea_segments[0]
        occurrence = None
        ambiguous = False
        for pickup in by_port[origin]:
            for dropoff in by_port[destination]:
                if dropoff <= pickup:
                    continue
                if occurrence:
                    ambiguous = True
                    break
                occurrence = (pickup, dropoff)
            if ambiguous:
                break
        if not occurrence or ambiguous:
            unresolved += 1
            continue
        for stage in stages[occurrence[0]:occurrence[1]]:
            stage['weight'] += weight
            stage['items'] += 1
            if customer:
                stage['parties'].add(customer)
    return True, [(s['weight'], s['items'], len(s['parties'])) for s in stages], unresolved




class Voyage(models.Model):
    _inherit = 'mg.voyage'

    mg_leg_projection_status = fields.Selection([
        ('invalid', 'Itinerary not continuous or schedule overlaps'),
        ('restricted', 'Access to the cargo or voyage sources is restricted'),
        ('no_cargo', 'No planned cargo to project'),
        ('partial', 'Some cargo cannot be uniquely matched to calls'),
        ('mapped', 'Planned cargo mapped; no operational or stability approval'),
    ], string='Planning coverage', compute='_compute_mg_leg_projection', compute_sudo=False)
    mg_leg_projection_peak_t = fields.Float(
        string='Peak mapped load (t)', digits=(16, 3),
        compute='_compute_mg_leg_projection', compute_sudo=False)
    mg_leg_projection_unresolved = fields.Integer(
        string='Unmatched cargo allocations', compute='_compute_mg_leg_projection', compute_sudo=False)

    @api.depends('origin_id', 'destination_id',
                 'leg_ids.sequence', 'leg_ids.origin_id', 'leg_ids.destination_id',
                 'leg_ids.planned_start', 'leg_ids.planned_end',
                 'cargo_ids.weight_tonnes', 'cargo_ids.shipment_id.partner_id',
                 'cargo_ids.shipment_id.leg_ids.mode', 'cargo_ids.shipment_id.leg_ids.origin_id',
                 'cargo_ids.shipment_id.leg_ids.destination_id')
    def _compute_mg_leg_projection(self):
        for voyage in self:
            valid, loads, unresolved = voyage._mg_planned_leg_rows()
            voyage.mg_leg_projection_status = ('restricted' if valid is None else 'invalid' if not valid else 'partial' if unresolved
                                               else 'mapped' if loads and voyage.cargo_ids else 'no_cargo')
            voyage.mg_leg_projection_peak_t = max((r[0] for r in loads.values()), default=0)
            voyage.mg_leg_projection_unresolved = unresolved

    @api.private
    def _mg_planned_leg_rows(self):
        try:
            return self._mg_project_native_leg_data()
        except AccessError:
            return None, {}, 0

    @api.private
    def _mg_project_native_leg_data(self):
        self.ensure_one()
        self.check_access('read')
        legs = self.leg_ids.sorted('sequence')
        cargo_allocations = self.cargo_ids
        legs.check_access('read')
        cargo_allocations.check_access('read')
        cargo_allocations.shipment_id.check_access('read')
        cargo_allocations.shipment_id.leg_ids.check_access('read')
        legs_data = [(l.origin_id.id, l.destination_id.id, l.planned_start, l.planned_end)
                     for l in legs if l.origin_id and l.destination_id and l.planned_start and l.planned_end]
        if len(legs_data) != len(legs):
            return False, {}, len(cargo_allocations)
        cargo = []
        for allocation in cargo_allocations:
            shipment = allocation.shipment_id
            sea = shipment.leg_ids.filtered(lambda segment: segment.mode == 'sea')
            cargo.append(([(seg.origin_id.id, seg.destination_id.id) for seg in sea],
                          allocation.weight_tonnes, shipment.partner_id.id))
        valid, loads, unresolved = project(legs_data, cargo, self.origin_id.id, self.destination_id.id)
        return valid, dict(zip((leg.id for leg in legs), loads)), unresolved


class VoyageLeg(models.Model):
    _inherit = 'mg.voyage.leg'

    mg_planned_leg_cargo_t = fields.Float(string='Mapped load (t)', digits=(16, 3),
                                         compute='_compute_mg_leg_load', compute_sudo=False)
    mg_planned_leg_cargo_lines = fields.Integer(string='Mapped allocations',
                                                compute='_compute_mg_leg_load', compute_sudo=False)
    mg_planned_leg_customers = fields.Integer(string='Distinct cargo customers',
                                              compute='_compute_mg_leg_load', compute_sudo=False)

    @api.depends('voyage_id.mg_leg_projection_status')
    def _compute_mg_leg_load(self):
        snapshots = {}
        for leg in self:
            voyage = leg.voyage_id
            if voyage and voyage not in snapshots:
                snapshots[voyage] = voyage._mg_planned_leg_rows()[1]
            load, line_count, parties = snapshots.get(voyage, {}).get(leg.id, (0, 0, 0))
            leg.mg_planned_leg_cargo_t = load
            leg.mg_planned_leg_cargo_lines = line_count
            leg.mg_planned_leg_customers = parties
