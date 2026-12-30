from lxml import etree
from odoo import Command
from odoo.tests import tagged, TransactionCase

@tagged('post_install','-at_install')
class TestFleetUX(TransactionCase):
    def test_labels_and_existing_workflow_constraints(self):
        self.env.user.sudo().write({"group_ids": [Command.link(self.env.ref(x).id) for x in (
            "mg_logistics_core.group_logistics_user", "mg_crew_work_rest.group_work_rest_supervisor",
        )]})
        self.env["res.lang"]._activate_lang("ar_001")
        for module in ("mg_majestic_release", "mg_crew"):
            self.env.ref("base.module_" + module)._update_translations(filter_lang="ar_001")
        cases=[
          ("mg_vessel.vessel_form","mg.vessel","form","//field[@name='dwt']","الحمولة الساكنة (طن)","Deadweight (t)"),
          ("maintenance.hr_equipment_view_form","maintenance.equipment","form","//field[@name='mg_target_hours']","عتبة استحقاق الصيانة (س تشغيل)","Maintenance due at running hours (h)"),
          ("mg_crew.crew_qualification_list","mg.crew.qualification","list","//field[@name='validity']","السريان بحسب التاريخ","Validity by date"),
          ("mg_crew_work_rest.work_rest_form","mg.crew.work.rest","form","//field[@name='duration_hours']","المدة المسجّلة (س:د)","Recorded duration (h:mm)"),
        ]
        for view, model, kind, field_xpath, ar,en in cases:
            for lang, expected in [("ar_001",ar),("en_US",en)]:
                with self.subTest(view=view,lang=lang):
                    arch = self.env[model].with_context(lang=lang).get_view(self.env.ref(view).id,kind)["arch"]
                    view_tree=etree.fromstring(arch.encode())
                    node=view_tree.xpath(field_xpath)[0]
                    self.assertEqual(node.get("string"),expected)
                    if model=="mg.crew.work.rest":
                        self.assertEqual(node.get("widget"),"float_time")
                        self.assertTrue(view_tree.xpath("//button[@name='action_void_for_correction']"))
        for xid in ("mg_marine_pms.menu_equipment","mg_marine_pms.marine_equipment"):
            self.assertEqual(self.env.ref(xid).with_context(lang="en_US").name,"Vessel equipment register")
            self.assertEqual(self.env.ref(xid).with_context(lang="ar_001").name,"معدات السفن")
