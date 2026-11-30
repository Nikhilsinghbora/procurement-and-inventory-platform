"""Permission catalogue and default role mapping (FR-16).

Permissions are action-level and enforced in the API/service layer. The role → permission mapping
below is the *seeded default*; it lives in the database and a System Administrator can change it.
Mappings marked PENDING in docs/decisions.md still need Apex stakeholder sign-off.
"""

from enum import StrEnum


class P(StrEnum):
    # Identity & administration
    USERS_READ = "users.read"
    USERS_MANAGE = "users.manage"
    ROLES_MANAGE = "roles.manage"
    AUDIT_READ = "audit.read"
    # Organisation
    ORG_READ = "org.read"
    ORG_MANAGE = "org.manage"
    # Material master
    MATERIALS_READ = "materials.read"
    MATERIALS_WRITE = "materials.write"
    MATERIALS_IMPORT = "materials.import"
    # Inventory
    INVENTORY_READ = "inventory.read"
    INVENTORY_OPENING_COUNT = "inventory.opening.count"
    INVENTORY_TRANSFER = "inventory.transfer"
    INVENTORY_DAMAGE = "inventory.damage"
    INVENTORY_ADJUST = "inventory.adjust"
    # Requisitions (FR-03/04)
    REQUISITIONS_CREATE = "requisitions.create"
    REQUISITIONS_READ_ALL = "requisitions.read_all"
    REQUISITIONS_APPROVE = "requisitions.approve"
    REQUISITIONS_ISSUE = "requisitions.issue"
    # Procurement requirements (FR-05)
    PROCUREMENT_READ = "procurement.read"
    PROCUREMENT_MANAGE = "procurement.manage"
    # Suppliers (FR-06)
    SUPPLIERS_READ = "suppliers.read"
    SUPPLIERS_WRITE = "suppliers.write"
    SUPPLIERS_VERIFY = "suppliers.verify_contacts"
    SUPPLIERS_RATING_OVERRIDE = "suppliers.rating_override"
    # RFQs & supplier communication (FR-07)
    RFQ_MANAGE = "rfq.manage"
    # Quotations, recommendations, purchasing (FR-08 … FR-11)
    QUOTATIONS_MANAGE = "quotations.manage"
    PURCHASE_PROPOSE = "purchase.propose"
    PURCHASE_APPROVE_L1 = "purchase.approve_l1"
    PURCHASE_APPROVE_L2 = "purchase.approve_l2"
    PO_READ = "po.read"
    PO_MANAGE = "po.manage"
    PO_AMEND = "po.amend"
    # Receipt, quality, replacement, invoices (FR-12 … FR-14)
    RECEIPTS_CREATE = "receipts.create"
    QUALITY_INSPECT = "quality.inspect"
    REPLACEMENT_MANAGE = "replacement.manage"
    INVOICES_READ = "invoices.read"
    INVOICES_MANAGE = "invoices.manage"
    INVOICES_APPROVE = "invoices.approve"
    # System configuration (collection window, approval policy, ...)
    SETTINGS_MANAGE = "settings.manage"


PERMISSION_DESCRIPTIONS: dict[P, str] = {
    P.USERS_READ: "View users",
    P.USERS_MANAGE: "Create/deactivate users and assign roles",
    P.ROLES_MANAGE: "Change role permissions",
    P.AUDIT_READ: "View audit history",
    P.ORG_READ: "View facilities and warehouses",
    P.ORG_MANAGE: "Create/modify facilities and warehouses",
    P.MATERIALS_READ: "View material master",
    P.MATERIALS_WRITE: "Create/modify material master and barcodes",
    P.MATERIALS_IMPORT: "Import material master / opening-stock reference files",
    P.INVENTORY_READ: "View stock balances and ledger",
    P.INVENTORY_OPENING_COUNT: "Record physically verified opening stock",
    P.INVENTORY_TRANSFER: "Transfer stock between warehouses",
    P.INVENTORY_DAMAGE: "Record damaged stock",
    P.INVENTORY_ADJUST: "Post inventory adjustments and reversals",
    P.REQUISITIONS_CREATE: "Raise material requisitions (and see own requisitions)",
    P.REQUISITIONS_READ_ALL: "View all material requisitions",
    P.REQUISITIONS_APPROVE: "Approve or reject material requisitions",
    P.REQUISITIONS_ISSUE: "Issue material against approved requisitions",
    P.PROCUREMENT_READ: "View shortages and procurement requirements",
    P.PROCUREMENT_MANAGE: "Consolidate, finalise, reopen and adjust procurement requirements",
    P.SUPPLIERS_READ: "View supplier master",
    P.SUPPLIERS_WRITE: "Create/modify suppliers, contacts and supplied materials",
    P.SUPPLIERS_VERIFY: "Verify supplier contacts and route unverified supplier messages",
    P.SUPPLIERS_RATING_OVERRIDE: "Override a supplier's calculated performance rating "
    "(reason required)",
    P.RFQ_MANAGE: "Create/send RFQs, record supplier responses and follow-ups",
    P.QUOTATIONS_MANAGE: "Extract, correct, validate and reject supplier quotations",
    P.PURCHASE_PROPOSE: "Generate recommendations and submit supplier allocations for approval",
    P.PURCHASE_APPROVE_L1: "Approve purchases up to the level-1 value limit",
    P.PURCHASE_APPROVE_L2: "Approve purchases of any value (level 2)",
    P.PO_READ: "View purchase orders",
    P.PO_MANAGE: "Send purchase orders to suppliers and record dispatch",
    P.PO_AMEND: "Request formal PO amendments and cancel purchase orders",
    P.RECEIPTS_CREATE: "Record goods receipts and return rejected goods to suppliers",
    P.QUALITY_INSPECT: "Record quality inspection results and evidence",
    P.REPLACEMENT_MANAGE: "Manage replacement/refund cases: commitments, deadline extensions, "
    "closure, PO short-close",
    P.INVOICES_READ: "View supplier invoices, reconciliation and credit notes",
    P.INVOICES_MANAGE: "Record supplier invoices, credit notes and payments",
    P.INVOICES_APPROVE: "Approve the undisputed portion of supplier invoices",
    P.SETTINGS_MANAGE: "Change system settings (collection window, approval policy)",
}

# Approval levels: a user's level is the highest approve_lN permission they hold.
APPROVAL_LEVELS: dict[int, P] = {1: P.PURCHASE_APPROVE_L1, 2: P.PURCHASE_APPROVE_L2}


class R(StrEnum):
    PRODUCTION_EMPLOYEE = "PRODUCTION_EMPLOYEE"
    WAREHOUSE_OPERATOR = "WAREHOUSE_OPERATOR"
    QUALITY_INSPECTOR = "QUALITY_INSPECTOR"
    PROCUREMENT_EMPLOYEE = "PROCUREMENT_EMPLOYEE"
    PROCUREMENT_MANAGER = "PROCUREMENT_MANAGER"
    FINANCE_EMPLOYEE = "FINANCE_EMPLOYEE"
    SENIOR_MANAGEMENT = "SENIOR_MANAGEMENT"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"


ROLE_NAMES: dict[R, str] = {
    R.PRODUCTION_EMPLOYEE: "Production Employee",
    R.WAREHOUSE_OPERATOR: "Warehouse Operator",
    R.QUALITY_INSPECTOR: "Quality Inspector",
    R.PROCUREMENT_EMPLOYEE: "Procurement Employee",
    R.PROCUREMENT_MANAGER: "Procurement Manager",
    R.FINANCE_EMPLOYEE: "Finance Employee",
    R.SENIOR_MANAGEMENT: "Senior Management / Authorised Approver",
    R.SYSTEM_ADMIN: "System Administrator",
}

_READ_COMMON = {P.ORG_READ, P.MATERIALS_READ, P.INVENTORY_READ}
_PROCUREMENT = {
    P.REQUISITIONS_READ_ALL,
    P.PROCUREMENT_READ,
    P.PROCUREMENT_MANAGE,
    P.SUPPLIERS_READ,
    P.SUPPLIERS_WRITE,
    P.RFQ_MANAGE,
    P.QUOTATIONS_MANAGE,
    P.PURCHASE_PROPOSE,
    P.PO_READ,
    P.PO_MANAGE,
    P.REPLACEMENT_MANAGE,
}

DEFAULT_ROLE_PERMISSIONS: dict[R, set[P]] = {
    R.PRODUCTION_EMPLOYEE: _READ_COMMON | {P.REQUISITIONS_CREATE},
    R.WAREHOUSE_OPERATOR: _READ_COMMON
    | {
        P.PO_READ,
        P.RECEIPTS_CREATE,
        P.INVENTORY_OPENING_COUNT,
        P.INVENTORY_TRANSFER,
        P.INVENTORY_DAMAGE,
        P.REQUISITIONS_READ_ALL,
        P.REQUISITIONS_ISSUE,
    },
    R.QUALITY_INSPECTOR: _READ_COMMON | {P.SUPPLIERS_READ, P.PO_READ, P.QUALITY_INSPECT},
    R.PROCUREMENT_EMPLOYEE: _READ_COMMON | _PROCUREMENT,
    R.PROCUREMENT_MANAGER: _READ_COMMON
    | _PROCUREMENT
    | {
        P.MATERIALS_WRITE,
        P.MATERIALS_IMPORT,
        P.INVENTORY_ADJUST,
        P.AUDIT_READ,
        P.USERS_READ,
        P.SUPPLIERS_VERIFY,
        P.SUPPLIERS_RATING_OVERRIDE,
        P.REQUISITIONS_APPROVE,
        P.PURCHASE_APPROVE_L1,
        P.PO_AMEND,
        P.INVOICES_READ,
    },
    R.FINANCE_EMPLOYEE: _READ_COMMON
    | {
        P.SUPPLIERS_READ,
        P.PROCUREMENT_READ,
        P.PO_READ,
        P.INVOICES_READ,
        P.INVOICES_MANAGE,
        P.INVOICES_APPROVE,
    },
    R.SENIOR_MANAGEMENT: _READ_COMMON
    | {
        P.AUDIT_READ,
        P.USERS_READ,
        P.INVENTORY_ADJUST,
        P.REQUISITIONS_READ_ALL,
        P.REQUISITIONS_APPROVE,
        P.PROCUREMENT_READ,
        P.SUPPLIERS_READ,
        P.PURCHASE_APPROVE_L1,
        P.PURCHASE_APPROVE_L2,
        P.PO_READ,
        P.PO_AMEND,
        P.INVOICES_READ,
        P.INVOICES_APPROVE,
    },
    R.SYSTEM_ADMIN: set(P),
}
