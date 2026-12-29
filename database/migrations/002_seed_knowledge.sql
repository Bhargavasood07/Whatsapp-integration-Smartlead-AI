-- Starter placeholder rows for O-Mission Crafting knowledge base.
-- Deliberately marked approved = FALSE until the owner fills in verified facts, prices, and policies.

INSERT INTO knowledge (title, category, content, approved)
VALUES
    (
        'Business Hours & Location',
        'hours',
        '[FILL IN] Working days, opening/closing hours, studio/pickup location, and holiday schedule for O-Mission Crafting.',
        FALSE
    ),
    (
        'Delivery Areas & Standard Timelines',
        'shipping',
        '[FILL IN] Cities/states served, courier partners, standard dispatch days, and shipping fee policy. Do NOT promise exact arrival dates.',
        FALSE
    ),
    (
        'Catalog & Customisation Overview',
        'catalog',
        '[FILL IN] Product categories, materials, standard sizes, and what can be customised.',
        FALSE
    ),
    (
        'Pricing & Payment Rules',
        'pricing',
        '[FILL IN] Approved starting prices, bulk/MOQ terms, advance payment rules, and GST/invoicing details. Bot must ALWAYS draft price quotes for owner approval.',
        FALSE
    ),
    (
        'Returns, Refunds & Escalation',
        'escalation',
        '[FILL IN] Return/damage replacement window and escalation contact. Complaints, refunds, and payment disputes are NEVER answered by AI.',
        FALSE
    )
ON CONFLICT (title) DO NOTHING;
