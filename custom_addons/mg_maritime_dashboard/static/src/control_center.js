/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { deserializeDate, deserializeDateTime, formatDate, formatDateTime } from "@web/core/l10n/dates";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MaritimeControlCenter extends Component {
    static template = "mg_maritime_dashboard.ControlCenter";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        const language = (document.documentElement.lang || "en").replace(/_/g, "-");
        this.number = new Intl.NumberFormat(language);
        this.percent = new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: 0 });
        this.state = useState({ loading: true, data: null, error: false, metricGroup: "overview", companyId: null });
        this.cards = [
            { key: "fleet", label: _t("Vessels in view"), icon: "fa-ship", tone: "navy", detail: _t("Active vessel records") },
            { key: "available", label: _t("Available now"), icon: "fa-anchor", tone: "teal", detail: _t("Recorded operational status") },
            { key: "executing", label: _t("Voyages in execution"), icon: "fa-compass", tone: "blue", detail: _t("In progress or suspended") },
            { key: "due", label: _t("Certificates due soon"), icon: "fa-certificate", tone: "gold", detail: _t("Company alert horizon") },
            { key: "expired", label: _t("Expired certificates"), icon: "fa-exclamation-triangle", tone: "red", detail: _t("Past recorded validity date") },
            { key: "operating", label: _t("Vessels operating"), icon: "fa-ship", tone: "blue", detail: _t("Recorded as operating") },
            { key: "maintenance", label: _t("Vessels in maintenance"), icon: "fa-wrench", tone: "gold", detail: _t("Recorded in maintenance") },
            { key: "departures_week", label: _t("Departures in the next 7 days"), icon: "fa-calendar", tone: "navy", detail: _t("Planned departure within 7 days") },
            { key: "late_departures", label: _t("Overdue departures"), icon: "fa-clock-o", tone: "red", detail: _t("Planned time passed; no actual departure") },
            { key: "ready_departures", label: _t("Voyages marked ready"), icon: "fa-check-circle", tone: "teal", detail: _t("Ready status; not yet departed") },
            { key: "suspended", label: _t("Suspended voyages"), icon: "fa-pause-circle", tone: "gold", detail: _t("Subset of voyages in execution") },
            { key: "cert_outside_alert", label: _t("Certificates beyond alert window"), icon: "fa-shield", tone: "teal", detail: _t("Recorded expiry after the company alert window") },
        ];
        this.metricGroups = [
            { key: "overview", title: _t("Overview"), metrics: ["fleet", "available", "executing", "due", "expired"] },
            { key: "fleet", title: _t("Fleet"), metrics: ["fleet", "available", "operating", "maintenance"] },
            { key: "voyages", title: _t("Voyages"), metrics: ["executing", "departures_week", "late_departures", "ready_departures", "suspended"] },
            { key: "certificates", title: _t("Certificates"), metrics: ["due", "expired", "cert_outside_alert"] },
        ];
        this.attention = [
            { key: "late_departures", label: _t("Overdue departures"), model: "mg.voyage", icon: "fa-clock-o" },
            { key: "expired", label: _t("Expired certificates"), model: "mg.vessel.certificate", icon: "fa-exclamation-triangle" },
            { key: "due", label: _t("Certificates due soon"), model: "mg.vessel.certificate", icon: "fa-certificate" },
        ];
        this.links = [
            { key: "fleet", title: _t("Vessel Register"), subtitle: _t("Identity, ownership and technical profile"), icon: "fa-ship" },
            { key: "voyages", title: _t("Voyage Control"), subtitle: _t("Plans, events and operational progress"), icon: "fa-compass" },
            { key: "ports", title: _t("Ports and Terminals"), subtitle: _t("Company-controlled maritime locations"), icon: "fa-map-marker" },
            { key: "certificates", title: _t("Vessel Certificates"), subtitle: _t("Validity dates and supporting evidence"), icon: "fa-certificate" },
        ];
        onWillStart(() => this.load());
    }

    get visibleCards() {
        const { metrics } = this.metricGroups.find(group => group.key === this.state.metricGroup);
        const cards = new Map(this.cards.map(card => [card.key, card]));
        return metrics.map(key => cards.get(key));
    }

    selectMetricGroup(key) {
        if (this.metricGroups.some(group => group.key === key)) {
            this.state.metricGroup = key;
        }
    }

    async selectCompany(event) {
        this.state.companyId = event.target.value ? Number(event.target.value) : null;
        await this.load();
    }

    async load() {
        this.state.loading = true;
        this.state.error = false;
        try {
            this.state.data = await this.orm.call("mg.maritime.dashboard", "get_snapshot", [this.state.companyId]);
        } catch {
            this.state.error = true;
            this.notification.add(_t("The maritime workspace could not be loaded. Check your access or retry."), { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    async openMetric(key) {
        const action = await this.orm.call("mg.maritime.dashboard", "get_drilldown_action", [key, this.state.companyId]);
        await this.action.doAction(action);
    }

    async openConfiguration() {
        const action = await this.orm.call("mg.maritime.dashboard", "get_configuration_action", []);
        await this.action.doAction(action);
    }

    openVoyage(id) {
        return this.openRecord("mg.voyage", id);
    }

    openRecord(model, id) {
        return this.action.doAction({ type: "ir.actions.act_window", res_model: model, res_id: id,
            views: [[false, "form"]], target: "current" });
    }

    formatAttentionDate(value, key) {
        return key === "late_departures" ? this.formatDate(value) : formatDate(deserializeDate(value));
    }

    formatDate(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "—";
    }

    get direction() {
        return localization.direction;
    }

    formatNumber(value) {
        return this.number.format(value);
    }

    formatPercentage(value) {
        return this.percent.format(value / 100);
    }

    statusShare(value) {
        const total = this.state.data.vessel_states.reduce((sum, status) => sum + status.count, 0);
        return total > 0 ? Math.min(100, Math.max(0, value * 100 / total)) : 0;
    }

    get companyNames() {
        return this.state.data.companies.map((company) => company.name).join(" · ");
    }
}

registry.category("actions").add("mg_maritime_dashboard.control_center", MaritimeControlCenter);
