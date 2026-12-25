import json
import os
import logging
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser
from odoo.addons.mg_general_cargo.tests.common import CargoFixture

from odoo.addons.mg_port_agency.tests.test_agency import TestAgency

log = logging.getLogger(__name__)


@tagged('post_install', '-at_install')
class TestCompleteSyntheticVoyage(CargoFixture, HttpCase):
    def _screen(self, voyage, name, user=None, tab=None, action_xmlid='mg_voyage.action_voyages'):
        mode = os.environ.get("VOYAGE_SCREEN_MODE")
        if mode != "on" and not (mode == "workspace" and name.startswith('workspace_')):
            return
        expected = json.dumps(voyage.display_name)
        ready = (f"Boolean(document.querySelector('.o_form_view')?.innerText.includes({expected}))"
                 if voyage._name == 'mg.voyage' else "Boolean(document.querySelector('.o_form_view .o_statusbar_status'))")
        code = """(async () => {
            const t = TAB;
            if (t) {
                const candidates = [...document.querySelectorAll('.o_notebook .nav-link')];
                const target = candidates.find(e => t.some(label => e.textContent.trim() === label));
                if (!target) throw new Error('Required stage tab is missing');
                target.click();
                await new Promise(resolve => setTimeout(resolve, 550));
                target.scrollIntoView({block: 'start', inline: 'nearest'});
            }
            await document.fonts.ready;
            await new Promise(resolve => setTimeout(resolve, 350));
            console.log('test successful');
        })();""".replace('TAB', json.dumps(tab))
        if tab == ['مركز الرحلة البحرية', 'Voyage workspace']:
            code = code.replace("console.log('test successful');", '''const panel = document.querySelector('.o_mg_voyage_workspace');
            if (!panel || panel.querySelectorAll('.o_mg_voyage_stage').length !== 4) {
                throw new Error('Expected four source evidence stages');
            }
            const columns = getComputedStyle(panel.querySelector('.o_mg_voyage_stages')).gridTemplateColumns.split(' ');
            if (columns.length !== (window.innerWidth < 620 ? 1 : 2)) throw new Error('Incorrect responsive grid');
            if (panel.scrollWidth > panel.clientWidth + 1) throw new Error('Workspace has horizontal overflow');
            const arabic = panel.innerText.includes('مركز الرحلة') || panel.innerText.includes('التفريغ والتسليم');
            if (getComputedStyle(panel).direction !== (arabic ? 'rtl' : 'ltr')) throw new Error('Wrong layout direction');
            const tab = document.querySelector('.o_mg_voyage_stage_actions button');
            if (!tab || tab.getBoundingClientRect().height < 40) throw new Error('Small touch target');
            console.log('test successful');''')
        original = ChromeBrowser._wait_code_ok

        def capture(browser, script, timeout, error_checker=None):
            value = original(browser, script, timeout, error_checker=error_checker)
            browser.take_screenshot(prefix=name + '_').result(timeout=15)
            return value
        action = self.env.ref(action_xmlid).id
        with patch.object(ChromeBrowser, '_wait_code_ok', capture):
            self.browser_js(f'/odoo/action-{action}/{voyage.id}', code,
                            ready=ready,
                            login=(user or self.maker).login, timeout=45)

    def _prepare_port_finance(self):
        groups = self.env.ref('mg_port_agency.group_agency_manager') | self.env.ref('mg_port_agency.group_agency_finance')
        for user in (self.maker, self.approver, self.manager, self.scoped):
            user.write({'group_ids': [Command.link(group.id) for group in groups]})
        self.agent = self.env['res.partner'].create({'name': 'SP07 synthetic appointed agent', 'company_id': self.company.id})
        Account = self.env['account.account'].with_company(self.company)
        self.expense = Account.create({'name': 'SP07 test port expense', 'code': 'SP07EXP',
            'account_type': 'expense', 'company_ids': [Command.set(self.company.ids)]})
        self.payable = Account.create({'name': 'SP07 test payable', 'code': 'SP07PAY',
            'account_type': 'liability_payable', 'reconcile': True, 'company_ids': [Command.set(self.company.ids)]})
        self.agent.with_company(self.company).property_account_payable_id = self.payable
        self.purchase_journal = self.env['account.journal'].create({'name': 'SP07 native vendor bills',
            'code': 'S7B', 'type': 'purchase', 'company_id': self.company.id, 'default_account_id': self.expense.id})
        for model in ('mg.port.agency.appointment', 'mg.port.pda', 'mg.port.fda'):
            self.env['mg.approval.policy'].create({
                'name': 'SP07 explicit test authority ' + model,
                'company_id': self.company.id, 'model_id': self.env['ir.model']._get_id(model),
                'minimum_amount': 0, 'approver_ids': [Command.set(self.approver.ids)], 'quorum': 1})

    _agency_approve = TestAgency._agency_approve
    _native_bill = TestAgency._native_bill
    _bill_reference = TestAgency._bill_reference

    def _prepare_agent_and_pda(self, port_call):
        appointment = self._as(self.env['mg.port.agency.appointment']).create({
            'port_call_id': port_call.id,
            'partner_id': self.agent.id,
            'contract_reference': 'Synthetic same-voyage agency appointment',
            'effective_from': fields.Date.today(),
        })
        self._agency_approve(appointment)
        self._as(appointment, self.manager).action_activate()
        pda = self._as(self.env['mg.port.pda']).create({
            'appointment_id': appointment.id,
            'contract_reference': 'Synthetic same-voyage port estimate',
            'line_ids': [Command.create({'description': 'Port loading service', 'quantity': 1, 'unit_price': 100})],
        })
        return self._agency_approve(pda)

    def _verify_original_port_invoice(self, pda, voyage):
        fda = self._as(self.env['mg.port.fda']).create({
            'pda_id': pda.id,
            'contract_reference': 'Synthetic same-voyage final port charges',
            'line_ids': [Command.create({'description': 'Port loading service delivered', 'quantity': 1, 'unit_price': 100})],
        })
        self._agency_approve(fda)
        bill = self._native_bill()
        fields_before = self.env['account.move'].search_count([('company_id', '=', self.company.id)])
        ref = self._bill_reference(fda, bill)
        reviewed = self._as(fda, self.manager)
        reviewed.action_record_accounting_review('Checked posted supplier invoice for this voyage only')
        reviewed.action_close()
        self.assertEqual(fda.state, 'closed')
        self.assertEqual(fda.voyage_id, voyage)
        self.assertEqual(fda.review_ids.invoice_ids, bill)
        self.assertFalse(fda.review_ids.snapshot['bank_execution_certified'])
        self.assertEqual(bill.state, 'posted')
        self.assertEqual(bill.amount_total, 100)
        domain = self._as(voyage, self.manager).action_mg_release_posted_port_references()['domain']
        self.assertEqual(self._as(ref, self.manager).search(domain), ref)
        self.assertEqual(self.env['account.move'].search_count([('company_id', '=', self.company.id)]), fields_before)
        return bill

    def test_single_voyage_from_planning_to_administrative_close(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', 'in', ['mg_voyage','mg_voyage_control','mg_general_cargo',
            'mg_maritime_documents','mg_port_agency','mg_majestic_release','mg_bunker','web'])])._update_translations(filter_lang='ar_001')
        for user in (self.maker, self.approver, self.manager):
            user.partner_id.lang = 'ar_001'
        
        ar = self._as(self.env['mg.voyage'], self.manager).with_context(lang='ar_001').get_view(
            self.env.ref('mg_voyage.voyage_form').id, 'form')['arch']
        self.assertIn('مركز الرحلة البحرية', ar)
        self.assertIn('التفريغ في الميناء لا يثبت استلام العميل للبضاعة.', ar)
        self.assertIn('المطابقة والإقفال', ar)
        en = self._as(self.env['mg.voyage'], self.manager).with_context(lang='en_US').get_view(
            self.env.ref('mg_voyage.voyage_form').id, 'form')['arch']
        self.assertIn('Voyage workspace', en)
        self.assertIn('Port discharge does not prove that the customer received the cargo.', en)
        self.assertIn('تسجيل الإقفال الإداري', ar)
        self.assertIn('إعداد المراجعة الإدارية', ar)
        self.assertIn('الإقفال الإداري لا يعتمد تكاليف الرحلة', ar)
        labels = self.env['mg.bunker.tank'].with_context(lang='ar_001').fields_get(['active'])
        self.assertEqual(labels['active']['string'], 'نشط')
        self._prepare_port_finance()
        shipment = self._cargo_shipment()
        shipment_leg = self._as(self.env['mg.shipment.leg']).create({
            'shipment_id': shipment.id, 'name': 'Synthetic sea-shipment leg',
            'mode': 'sea', 'origin_id': self.origin.id, 'destination_id': self.destination.id,
        })
        shipment.action_plan()
        self.assertEqual(shipment.state, 'planned')
        v = self._cargo_voyage(shipment=shipment)
        cargo = v.cargo_ids
        load_port = self._port_call(v, sequence=10, agent_id=self.agent.id)
        pda = self._prepare_agent_and_pda(load_port)
        discharge_port = self._port_call(
            v, sequence=20, port_id=self.destination.id,
            planned_start=v.planned_end - timedelta(hours=2),
            planned_end=v.planned_end - timedelta(hours=1))
        self._screen(v, '01_draft')
        v.action_plan()
        self._screen(v, '02_planned')
        v.action_submit()
        self._screen(v, '03_pending', self.approver)
        self._as(v,self.approver).action_approve()
        self._screen(v, '04_approved')
        v.action_ready()
        self._screen(v, '05_ready')
        approval = v.approval_snapshot_hash
        v.action_start()
        shipment.action_start()
        shipment_leg.actual_start = v.actual_start
        self._screen(v, '06_sailing')
        load_port.action_arrive()
        self._tally(cargo, port_call_id=load_port.id, weight_tonnes=100, package_count=20).action_file()
        load_port.action_depart()
        self._screen(load_port, '06a_loading_port', action_xmlid='mg_voyage_control.action_port_calls')
        v.leg_ids.action_start()
        now = fields.Datetime.to_string(v.actual_start)
        m = self._as(self.env['mg.voyage.noon.report'])
        payload = {'reported_at': now, 'issued_at': now, 'report_type': 'noon',
                   'sailing_hours': 1, 'distance_nm': 10, 'weather': 'Synthetic only'}
        request_uuid = str(uuid4())
        first = m.ingest(v.id, request_uuid, payload)
        self.assertEqual(first, m.ingest(v.id, request_uuid, payload))
        self.assertEqual(m.browse(first).state, 'filed')
        self._screen(v, '07_noon_report', tab=['Noon Reports','تقارير الظهيرة','التقارير اليومية'])
        with self.assertRaises(UserError), self.cr.savepoint():
            v.action_complete()
        v.leg_ids.action_complete()
        discharge_port.action_arrive()
        self._tally(cargo, port_call_id=discharge_port.id, event_type='discharging',
                    weight_tonnes=100, package_count=20).action_file()
        discharge_port.action_depart()
        self._screen(discharge_port, '08a_discharge_port', action_xmlid='mg_voyage_control.action_port_calls')
        self.assertEqual((cargo.loaded_weight_tonnes, cargo.discharged_weight_tonnes,
                          cargo.onboard_weight_tonnes, cargo.onboard_package_count), (100, 100, 0, 0))
        self._screen(v, '08_cargo', tab=['Cargo','البضائع','الشحنة','الحمولة'])
        # Use the native document approval path on this same voyage and shipment.
        group = self.env.ref('mg_maritime_documents.group_document_manager')
        for user in (self.maker, self.approver, self.manager):
            user.write({'group_ids': [Command.link(group.id)]})
        authority = self.env['mg.maritime.document.type'].create({
            'name': 'Synthetic document authority', 'code': 'UAT-MANIFEST', 'company_id': self.company.id,
            'kind': 'manifest', 'authority_reference': 'Synthetic test only',
            'issuer_ids': [Command.set(self.manager.ids)], 'effective_from': fields.Date.today()})
        self.env['mg.approval.policy'].create({
            'name':'Synthetic manifest approval', 'company_id':self.company.id,
            'model_id':self.env['ir.model']._get_id('mg.maritime.document'), 'minimum_amount':0,
            'approver_ids':[Command.set(self.approver.ids)], 'quorum':1})
        doc = self._as(self.env['mg.maritime.document']).create({
            'type_id':authority.id, 'vessel_id':self.vessel.id, 'voyage_id':v.id,
            'shipment_id':cargo.shipment_id.id,'title':'Synthetic general cargo manifest',
            'content':'100 tonnes / 20 packages; synthetic only'})
        doc.action_submit()
        self._as(doc,self.approver).action_approve()
        self.assertTrue(doc.sealed)
        self._screen(doc, '08b_manifest_approved', action_xmlid='mg_maritime_documents.action_documents')
        bill = self._verify_original_port_invoice(pda, v)
        v.action_complete()
        self._screen(v, '09_operations_completed')
        shipment_leg.actual_end = v.actual_end
        self.assertEqual(shipment.state, 'in_transit', 'Discharge is not customer proof of delivery')
        unrelated = self._cargo_shipment()
        actor = self._as(v, self.manager)
        shipment_action = actor.action_mg_release_shipments()
        tallies_action = actor.action_mg_release_tallies()
        self.assertEqual(self._as(shipment, self.manager).search(shipment_action['domain']), shipment)
        self.assertNotIn(unrelated.id, self._as(shipment, self.manager).search(shipment_action['domain']).ids)
        self.assertEqual(self._as(cargo.tally_ids, self.manager).search(tallies_action['domain']), cargo.tally_ids)
        self.assertFalse(shipment_action['context']['create'])
        for method in ('action_mg_release_shipments', 'action_mg_release_tallies'):
            with self.assertRaises(AccessError):
                getattr(v.with_user(self.env.ref('base.public_user')), method)()
        v.write({'financial_review_note':'Synthetic administrative handover only',
                 'close_note':'Synthetic without financial certification'})
        v.action_financial_review()
        self._screen(v, '10_financial_handover', self.manager)
        self._as(v,self.manager).action_close()
        workspace = ['مركز الرحلة البحرية', 'Voyage workspace']
        self.browser_size = '1300,1040'
        self._screen(v, 'workspace_ar_desktop', self.manager, tab=workspace)
        self.browser_size = '390,1050'
        self._screen(v, 'workspace_ar_mobile', self.manager, tab=workspace)
        self.manager.partner_id.lang = 'en_US'
        self.browser_size = '1300,1040'
        self._screen(v, 'workspace_en_desktop', self.manager, tab=workspace)
        closure = v.close_ids.filtered(lambda r: r.kind == 'administrative_close')
        self.assertEqual(v.state,'closed')
        self.assertEqual(closure.snapshot['review_scope'],'administrative_handover_only')
        self.assertEqual(v.approval_snapshot_hash,approval)
        self.assertTrue(v.actual_start and v.actual_end)
        log.info('SYNTHETIC_VOYAGE_EVIDENCE %s', json.dumps({
            'voyage':v.name, 'shipment':shipment.name, 'shipment_state':shipment.state, 'distance_planned_nm':v.distance_nm, 'state':v.state,
            'sea_legs':v.leg_ids.mapped('state'), 'port_calls':[load_port.state,discharge_port.state],
            'loaded_t':cargo.loaded_weight_tonnes,'discharged_t':cargo.discharged_weight_tonnes,
            'onboard_t':cargo.onboard_weight_tonnes,'onboard_packages':cargo.onboard_package_count,
            'daily_report_replay_same_id': True,'manifest_state':doc.state,'manifest_issued':False,
            'closure_scope':closure.snapshot['review_scope'],'finance_certified':False, 'same_voyage_port_invoice':bill.name, 'posted_port_cost':bill.amount_total,
        }))
