# خريطة اعتماديات الإضافات الفعلية | ملف الميناء والنقل

السهم من الإضافة إلى ما تعتمد عليه. الأسماء مستخرجة من manifests الفعلية، لا من التصور.

فُحصت 33 إضافة مخصصة دون دورة. يشمل ملف هذه الدفعة 12 إضافة مخصصة.

~~~mermaid
graph TD
    M0["mg_land_transport"]
    M1["mg_logistics_approval"]
    M2["mg_logistics_core"]
    M3["mg_port_native_receipt"]
    M4["mg_road_dispatch_plan"]
    M5["mg_road_map_route"]
    M6["mg_road_native_weight"]
    M7["mg_road_pricing_review"]
    M8["mg_road_purchase_trace"]
    M9["mg_sale_address_transport"]
    M10["mg_sale_land_transport"]
    M11["mg_shipment"]
    M0 --> M1
    M0 --> M11
    M1 --> M2
    M3 --> M11
    M4 --> M5
    M4 --> M6
    M4 --> M8
    M5 --> M9
    M6 --> M9
    M7 --> M4
    M8 --> M9
    M9 --> M10
    M10 --> M0
    M11 --> M2
~~~

اعتماديات Odoo القياسية لهذا الملف: account, analytic, base, fleet, hr, mail, product, purchase_stock, sale_management, sale_stock.
