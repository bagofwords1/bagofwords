#!/usr/bin/env python3
"""Mock SAP Business One Service Layer, for the sap_business_one connector.

SAP Business One is licensed ERP software with no public sandbox, so this
stands in at the protocol level. One process serves the three parts of a
Business One landscape the connector talks to:

* the **Service Layer** (`/b1s/v1` as OData 3, `/b1s/v2` as OData 4),
* the **System Landscape Directory** (`/sld/sld0100.svc`), and
* an **authentication server** (OpenID Connect, under `/auth/realms/sapb1`).

Deliberately faithful to the details that shape a client:

* **Session sign-in.** `POST /Login` with `CompanyDB`, `UserName`, `Password`
  answers with `SessionId`, `Version`, `SessionTimeout` and the cookies
  `B1SESSION` and `ROUTEID`. A request without a live session is a 401 with
  error code 301. Sessions idle out (`--session-timeout`, minutes).
* **Token sign-in.** `Authorization: Bearer <token>` plus `x-b1-companyid`.
  The SLD's `GetOpenIDConnectProvider` names the discovery document and
  `CurrentUserInfo?IncludeB1UserBinding=true` lists the companies a token's
  user is bound to. Authorization-code (with PKCE), refresh-token and
  client-credentials grants are served.
* **Error bodies differ by protocol version**: `message` is
  `{"lang", "value"}` on v1 and a plain string on v2.
* **Paging.** 20 rows a page unless `Prefer: odata.maxpagesize=N` (echoed in
  `Preference-Applied`; 0 turns paging off). The next link is
  `odata.nextLink` on v1 and `@odata.nextLink` on v2.
* **`$filter`** takes `eq ne gt ge lt le and or not`, parentheses, and
  `startswith`, `endswith`, `contains`, `substringof`. An enum column matches
  its member name or its stored value; dates match in several spellings.
  Arithmetic is refused outside a cross-join.
* **`$apply`** does `filter(...)`, `groupby((...))` and `aggregate(...)` with
  `sum`, `average`, `min`, `max`, `countdistinct` and `$count`.
* **`$crossjoin(A,B)`** needs `$expand` or `$apply`; bare, it answers error
  -1000 "invalid $crossjoin query". A cross-join over a collection
  (`Orders/DocumentLines`) is served only by `POST QueryService_PostQuery`,
  whose answer is JSON text sent as `text/plain`.
* **Lines are complex-type collections**, not entity sets: `DocumentLines`
  comes back nested inside its document and has no address of its own.
* **Authorizations are per user.** `sales` may not open purchasing or finance
  objects (HTTP 403), `manager` may open everything.
* **`--no-hana`** turns off `$apply`, `$crossjoin` and the query service, the
  way a server without those features answers.
* **Unknown properties are 400s naming the property**; names are
  case-sensitive.

All data is synthetic and generated from a fixed seed.

Run:  uv run python tools/sap_business_one/mock_server.py [--port 8905]
Then point a SAP Business One connection at:
    Service Layer URL = http://127.0.0.1:8905
    Company Database  = SBODEMOUS
    User / password   = manager / manager   (or sales / sales)
    SLD URL           = http://127.0.0.1:8905      (identity-provider sign-in)
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import random
import re
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlencode
from xml.sax.saxutils import quoteattr

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

app = FastAPI()

COMPANY_DB = "SBODEMOUS"
COMPANY_ID = "17"
REALM = "/auth/realms/sapb1"

# Business One users: password and the entity sets each may not open.
_FINANCE = {"JournalEntries", "ChartOfAccounts", "PurchaseOrders", "PurchaseInvoices", "VendorPayments"}
USERS: Dict[str, dict] = {
    "manager": {"password": "manager", "denied": set()},
    "sales": {"password": "sales", "denied": set(_FINANCE)},
    "b1ext_dsuser": {"password": None, "denied": set()},
}
# Identity-provider accounts and the Business One user each is bound to.
IDP_USERS: Dict[str, dict] = {
    "dana@example.com": {"password": "dana-pass", "b1_user": "sales", "companies": [COMPANY_DB]},
    "omar@example.com": {"password": "omar-pass", "b1_user": "manager", "companies": [COMPANY_DB]},
    "nocompany@example.com": {"password": "nc-pass", "b1_user": "sales", "companies": []},
}
# OIDC clients, as the Extension Single Sign-On Manager would register them.
WEB_CLIENT = {"client_id": "b1-ext-11111111-2222-3333-4444-555555555555", "client_secret": "web-secret"}
DAEMON_CLIENT = {"client_id": "b1-ext-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "client_secret": "daemon-secret",
                 "b1_user": "b1ext_dsuser"}


class State:
    """Everything a test may want to change or read back."""

    def __init__(self):
        self.session_timeout_minutes = 30.0
        self.access_token_seconds = 300.0
        self.hana = True
        self.labels = False
        self.default_page_size = 20
        self.reset()

    def reset(self) -> None:
        self.sessions: Dict[str, dict] = {}
        self.tokens: Dict[str, dict] = {}
        self.refresh_tokens: Dict[str, dict] = {}
        self.codes: Dict[str, dict] = {}
        self.requests: List[dict] = []
        self.logins = 0
        self.logouts = 0
        self.token_grants: List[str] = []


STATE = State()


# ── schema ──────────────────────────────────────────────────────────────────

ENUMS: Dict[str, List[Tuple[str, str]]] = {
    "BoCardTypes": [("cCustomer", "C"), ("cSupplier", "S"), ("cLid", "L")],
    "BoYesNoEnum": [("tNO", "N"), ("tYES", "Y")],
    "BoStatus": [("bost_Open", "O"), ("bost_Close", "C")],
    "BoDocumentTypes": [("dDocument_Items", "I"), ("dDocument_Service", "S")],
    "BoAccountTypes": [("at_Revenues", "I"), ("at_Expenses", "E"), ("at_Other", "N")],
}

# type -> {"key": [...], "props": [(name, type, label)], "navs": {name: (type, [(prop, ref)])}}
TYPES: Dict[str, dict] = {
    "BusinessPartner": {"entity": True, "key": ["CardCode"], "props": [
        ("CardCode", "Edm.String", "BP Code"), ("CardName", "Edm.String", "BP Name"),
        ("CardType", "SAPB1.BoCardTypes", "BP Type"), ("GroupCode", "Edm.Int32", "Group Code"),
        ("Country", "Edm.String", "Country"), ("City", "Edm.String", "City"),
        ("Phone1", "Edm.String", "Telephone 1"), ("EmailAddress", "Edm.String", "E-Mail"),
        ("CurrentAccountBalance", "Edm.Double", "Account Balance"), ("CreditLimit", "Edm.Double", "Credit Limit"),
        ("Valid", "SAPB1.BoYesNoEnum", "Active"), ("SalesPersonCode", "Edm.Int32", "Sales Employee"),
        ("U_Segment", "Edm.String", "Segment"),
        ("ContactEmployees", "Collection(SAPB1.ContactEmployee)", None),
        ("BPAddresses", "Collection(SAPB1.BPAddress)", None),
    ], "navs": {}},
    "ContactEmployee": {"props": [
        ("CardCode", "Edm.String", "BP Code"), ("Name", "Edm.String", "Contact Person Name"),
        ("Phone1", "Edm.String", "Telephone 1"), ("E_Mail", "Edm.String", "E-Mail"),
    ]},
    "BPAddress": {"props": [
        ("BPCode", "Edm.String", "BP Code"), ("AddressName", "Edm.String", "Address Name"),
        ("City", "Edm.String", "City"), ("Country", "Edm.String", "Country"),
    ]},
    "BusinessPartnerGroup": {"entity": True, "key": ["Code"], "props": [
        ("Code", "Edm.Int32", "Code"), ("Name", "Edm.String", "Group Name"),
        ("Type", "SAPB1.BoCardTypes", "Group Type"),
    ]},
    "Item": {"entity": True, "key": ["ItemCode"], "props": [
        ("ItemCode", "Edm.String", "Item No."), ("ItemName", "Edm.String", "Item Description"),
        ("ItemsGroupCode", "Edm.Int32", "Item Group"), ("QuantityOnStock", "Edm.Double", "In Stock"),
        ("AvgStdPrice", "Edm.Double", "Item Cost"), ("InventoryItem", "SAPB1.BoYesNoEnum", "Inventory Item"),
        ("SalesItem", "SAPB1.BoYesNoEnum", "Sales Item"), ("U_Brand", "Edm.String", "Brand"),
        ("ItemWarehouseInfoCollection", "Collection(SAPB1.ItemWarehouseInfo)", None),
        ("ItemPrices", "Collection(SAPB1.ItemPrice)", None),
    ]},
    "ItemWarehouseInfo": {"props": [
        ("ItemCode", "Edm.String", "Item No."), ("WarehouseCode", "Edm.String", "Warehouse Code"),
        ("InStock", "Edm.Double", "In Stock"), ("Committed", "Edm.Double", "Committed"),
        ("Ordered", "Edm.Double", "Ordered"),
    ]},
    "ItemPrice": {"props": [
        ("PriceList", "Edm.Int32", "Price List"), ("Price", "Edm.Double", "Price"),
        ("Currency", "Edm.String", "Currency"),
    ]},
    "ItemGroups": {"entity": True, "key": ["Number"], "props": [
        ("Number", "Edm.Int32", "Number"), ("GroupName", "Edm.String", "Group Name"),
    ]},
    "Warehouse": {"entity": True, "key": ["WarehouseCode"], "props": [
        ("WarehouseCode", "Edm.String", "Warehouse Code"), ("WarehouseName", "Edm.String", "Warehouse Name"),
        ("City", "Edm.String", "City"),
    ]},
    "SalesPerson": {"entity": True, "key": ["SalesEmployeeCode"], "props": [
        ("SalesEmployeeCode", "Edm.Int32", "Sales Employee Code"),
        ("SalesEmployeeName", "Edm.String", "Sales Employee Name"),
    ]},
    "Document": {"entity": True, "key": ["DocEntry"], "props": [
        ("DocEntry", "Edm.Int32", "Internal Number"), ("DocNum", "Edm.Int32", "Document Number"),
        ("DocType", "SAPB1.BoDocumentTypes", "Document Type"), ("DocDate", "Edm.DateTime", "Posting Date"),
        ("DocDueDate", "Edm.DateTime", "Due Date"), ("CardCode", "Edm.String", "Customer/Supplier Code"),
        ("CardName", "Edm.String", "Customer/Supplier Name"), ("DocTotal", "Edm.Double", "Document Total"),
        ("VatSum", "Edm.Double", "Total Tax"), ("DocCurrency", "Edm.String", "Document Currency"),
        ("DocRate", "Edm.Double", "Exchange Rate"), ("DocumentStatus", "SAPB1.BoStatus", "Document Status"),
        ("Cancelled", "SAPB1.BoYesNoEnum", "Canceled"), ("SalesPersonCode", "Edm.Int32", "Sales Employee"),
        ("NumAtCard", "Edm.String", "Customer/Supplier Ref. No."), ("Comments", "Edm.String", "Remarks"),
        ("U_Channel", "Edm.String", "Channel"),
        ("AddressExtension", "SAPB1.AddressExtension", None),
        ("DocumentLines", "Collection(SAPB1.DocumentLine)", None),
        ("DocumentInstallments", "Collection(SAPB1.DocumentInstallment)", None),
    ], "navs": {"BusinessPartner": ("BusinessPartner", [("CardCode", "CardCode")])}},
    "DocumentLine": {"props": [
        ("DocEntry", "Edm.Int32", "Document Internal ID"), ("LineNum", "Edm.Int32", "Row Number"),
        ("ItemCode", "Edm.String", "Item No."), ("ItemDescription", "Edm.String", "Item/Service Description"),
        ("Quantity", "Edm.Double", "Quantity"), ("Price", "Edm.Double", "Price After Discount"),
        ("LineTotal", "Edm.Double", "Row Total"), ("WarehouseCode", "Edm.String", "Warehouse Code"),
        ("LineStatus", "SAPB1.BoStatus", "Row Status"),
    ]},
    "DocumentInstallment": {"props": [
        ("DueDate", "Edm.DateTime", "Due Date"), ("Percentage", "Edm.Double", "Percentage"),
        ("Total", "Edm.Double", "Total"),
    ]},
    "AddressExtension": {"props": [
        ("ShipToCity", "Edm.String", "Ship-to City"), ("ShipToCountry", "Edm.String", "Ship-to Country"),
    ]},
    "Payment": {"entity": True, "key": ["DocEntry"], "props": [
        ("DocEntry", "Edm.Int32", "Internal Number"), ("DocNum", "Edm.Int32", "Document Number"),
        ("DocDate", "Edm.DateTime", "Posting Date"), ("CardCode", "Edm.String", "BP Code"),
        ("CashSum", "Edm.Double", "Cash Sum"), ("TransferSum", "Edm.Double", "Transfer Sum"),
        ("DocCurrency", "Edm.String", "Document Currency"),
        ("PaymentInvoices", "Collection(SAPB1.PaymentInvoice)", None),
    ]},
    "PaymentInvoice": {"props": [
        ("DocEntry", "Edm.Int32", "Invoice Internal ID"), ("LineNum", "Edm.Int32", "Row Number"),
        ("SumApplied", "Edm.Double", "Sum Applied"),
    ]},
    "JournalEntry": {"entity": True, "key": ["JdtNum"], "props": [
        ("JdtNum", "Edm.Int32", "Number"), ("ReferenceDate", "Edm.DateTime", "Posting Date"),
        ("Memo", "Edm.String", "Remarks"),
        ("JournalEntryLines", "Collection(SAPB1.JournalEntryLine)", None),
    ]},
    "JournalEntryLine": {"props": [
        ("Line_ID", "Edm.Int32", "Row Number"), ("AccountCode", "Edm.String", "Account Code"),
        ("Debit", "Edm.Double", "Debit"), ("Credit", "Edm.Double", "Credit"),
        ("ShortName", "Edm.String", "BP/Account Code"),
    ]},
    "ChartOfAccount": {"entity": True, "key": ["Code"], "props": [
        ("Code", "Edm.String", "Account Code"), ("Name", "Edm.String", "Account Name"),
        ("Balance", "Edm.Double", "Balance"), ("AccountType", "SAPB1.BoAccountTypes", "Account Type"),
    ]},
    "Currency": {"entity": True, "key": ["Code"], "props": [
        ("Code", "Edm.String", "Currency Code"), ("Name", "Edm.String", "Currency"),
    ]},
    "Country": {"entity": True, "key": ["Code"], "props": [
        ("Code", "Edm.String", "Country Code"), ("Name", "Edm.String", "Country"),
    ]},
    "U_BOW_REGIONS": {"entity": True, "key": ["Code"], "props": [
        ("Code", "Edm.String", "Code"), ("Name", "Edm.String", "Name"),
        ("U_Manager", "Edm.String", "Manager"), ("U_Target", "Edm.Double", "Target"),
    ]},
}

# entity set -> (type, label, database table)
ENTITY_SETS: Dict[str, Tuple[str, str, str]] = {
    "BusinessPartners": ("BusinessPartner", "Business Partners", "OCRD"),
    "BusinessPartnerGroups": ("BusinessPartnerGroup", "Business Partner Groups", "OCRG"),
    "Items": ("Item", "Items", "OITM"),
    "ItemGroups": ("ItemGroups", "Item Groups", "OITB"),
    "Warehouses": ("Warehouse", "Warehouses", "OWHS"),
    "SalesPersons": ("SalesPerson", "Sales Employees", "OSLP"),
    "Quotations": ("Document", "Sales Quotation", "OQUT"),
    "Orders": ("Document", "Sales Order", "ORDR"),
    "DeliveryNotes": ("Document", "Delivery", "ODLN"),
    "Invoices": ("Document", "A/R Invoice", "OINV"),
    "CreditNotes": ("Document", "A/R Credit Memo", "ORIN"),
    "PurchaseOrders": ("Document", "Purchase Order", "OPOR"),
    "PurchaseInvoices": ("Document", "A/P Invoice", "OPCH"),
    "IncomingPayments": ("Payment", "Incoming Payments", "ORCT"),
    "VendorPayments": ("Payment", "Outgoing Payments", "OVPM"),
    "JournalEntries": ("JournalEntry", "Journal Entry", "OJDT"),
    "ChartOfAccounts": ("ChartOfAccount", "G/L Accounts", "OACT"),
    "Currencies": ("Currency", "Currencies", "OCRN"),
    "Countries": ("Country", "Countries", "OCRY"),
    "U_BOW_REGIONS": ("U_BOW_REGIONS", "Regions", "@BOW_REGIONS"),
}

ROWS: Dict[str, List[dict]] = {}


def _props(type_name: str) -> Dict[str, str]:
    return {name: edm for name, edm, _ in TYPES[type_name]["props"]}


def _short(edm: str) -> str:
    return edm.rsplit(".", 1)[-1].rstrip(")")


def _collection(edm: str) -> Optional[str]:
    m = re.fullmatch(r"Collection\(SAPB1\.(\w+)\)", edm)
    return m.group(1) if m else None


# ── data ────────────────────────────────────────────────────────────────────

def seed(orders: int = 420, seed_value: int = 7) -> None:
    rng = random.Random(seed_value)
    ROWS.clear()
    cities = [("New York", "US"), ("Chicago", "US"), ("Austin", "US"), ("Toronto", "CA"),
              ("London", "GB"), ("Berlin", "DE"), ("Tel Aviv", "IL"), ("Madrid", "ES")]
    segments = ["Enterprise", "Mid-Market", "SMB"]
    brands = ["Northwind", "Contoso", "Fabrikam", "Litware"]
    channels = ["Web", "Phone", "Partner", "Store"]

    ROWS["BusinessPartnerGroups"] = [
        {"Code": 100, "Name": "Retail", "Type": "cCustomer"}, {"Code": 101, "Name": "Wholesale", "Type": "cCustomer"},
        {"Code": 102, "Name": "Distributors", "Type": "cCustomer"}, {"Code": 200, "Name": "Vendors", "Type": "cSupplier"},
    ]
    ROWS["SalesPersons"] = [{"SalesEmployeeCode": i, "SalesEmployeeName": name} for i, name in enumerate(
        ["Dana Levi", "Omar Haddad", "Mia Chen", "Luca Rossi", "Sara Novak"], start=1)]
    ROWS["Warehouses"] = [{"WarehouseCode": c, "WarehouseName": n, "City": city} for c, n, city in [
        ("01", "Main Warehouse", "New York"), ("02", "West Coast", "Austin"), ("03", "Europe", "Berlin")]]
    ROWS["ItemGroups"] = [{"Number": n, "GroupName": g} for n, g in [
        (100, "Laptops"), (101, "Monitors"), (102, "Accessories"), (103, "Services")]]
    ROWS["Currencies"] = [{"Code": c, "Name": n} for c, n in [("USD", "US Dollar"), ("EUR", "Euro"), ("ILS", "Shekel")]]
    ROWS["Countries"] = [{"Code": c, "Name": n} for c, n in [
        ("US", "United States"), ("CA", "Canada"), ("GB", "United Kingdom"), ("DE", "Germany"),
        ("IL", "Israel"), ("ES", "Spain")]]
    ROWS["U_BOW_REGIONS"] = [
        {"Code": "NA", "Name": "North America", "U_Manager": "Dana Levi", "U_Target": 1500000.0},
        {"Code": "EU", "Name": "Europe", "U_Manager": "Luca Rossi", "U_Target": 900000.0},
        {"Code": "IL", "Name": "Israel", "U_Manager": "Omar Haddad", "U_Target": 400000.0},
    ]

    partners = []
    for i in range(1, 61):
        supplier = i > 46
        code = f"{'S' if supplier else 'C'}{i:04d}"
        city, country = cities[i % len(cities)]
        name = f"{'Supply' if supplier else 'Customer'} {['Atlas', 'Borealis', 'Cobalt', 'Delta', 'Ember', 'Fjord'][i % 6]} {i}"
        if i == 7:
            name = "O'Brien Trading"
        partners.append({
            "CardCode": code, "CardName": name, "CardType": "cSupplier" if supplier else "cCustomer",
            "GroupCode": 200 if supplier else 100 + i % 3, "Country": country, "City": city,
            "Phone1": f"+1-555-{1000 + i}", "EmailAddress": None if i % 9 == 0 else f"contact{i}@example.com",
            "CurrentAccountBalance": round(rng.uniform(-2000, 60000), 2), "CreditLimit": float(rng.choice([10000, 25000, 50000])),
            "Valid": "tNO" if i % 13 == 0 else "tYES", "SalesPersonCode": 1 + i % 5,
            "U_Segment": segments[i % 3],
            "ContactEmployees": [{"CardCode": code, "Name": f"Contact {i}-{k}", "Phone1": f"+1-555-{2000 + i * 3 + k}",
                                  "E_Mail": f"person{i}.{k}@example.com"} for k in range(1 + i % 2)],
            "BPAddresses": [{"BPCode": code, "AddressName": kind, "City": city, "Country": country}
                            for kind in (["Bill To", "Ship To"] if i % 2 else ["Bill To"])],
        })
    ROWS["BusinessPartners"] = partners
    customers = [p for p in partners if p["CardType"] == "cCustomer"]
    suppliers = [p for p in partners if p["CardType"] == "cSupplier"]

    items = []
    for i in range(1, 37):
        code = f"A{i:05d}"
        group = 100 + i % 4
        price = round(rng.uniform(15, 1800), 2)
        items.append({
            "ItemCode": code, "ItemName": f"{ROWS['ItemGroups'][i % 4]['GroupName'][:-1]} Model {i}",
            "ItemsGroupCode": group, "QuantityOnStock": float(rng.randint(0, 900)), "AvgStdPrice": round(price * 0.6, 2),
            "InventoryItem": "tNO" if group == 103 else "tYES", "SalesItem": "tYES", "U_Brand": brands[i % 4],
            "ItemWarehouseInfoCollection": [
                {"ItemCode": code, "WarehouseCode": w["WarehouseCode"], "InStock": float(rng.randint(0, 300)),
                 "Committed": float(rng.randint(0, 40)), "Ordered": float(rng.randint(0, 80))}
                for w in ROWS["Warehouses"]],
            "ItemPrices": [{"PriceList": 1, "Price": price, "Currency": "USD"},
                           {"PriceList": 2, "Price": round(price * 0.9, 2), "Currency": "USD"}],
        })
    ROWS["Items"] = items

    start = dt.date(2025, 1, 2)

    def documents(count: int, parties: List[dict], first_entry: int) -> List[dict]:
        out = []
        for n in range(count):
            entry = first_entry + n
            party = parties[rng.randrange(len(parties))]
            date = start + dt.timedelta(days=rng.randrange(0, 720))
            lines = []
            for k in range(rng.randint(1, 5)):
                item = items[rng.randrange(len(items))]
                qty = float(rng.randint(1, 40))
                price = item["ItemPrices"][0]["Price"]
                lines.append({
                    "DocEntry": entry, "LineNum": k, "ItemCode": item["ItemCode"],
                    "ItemDescription": item["ItemName"], "Quantity": qty, "Price": price,
                    "LineTotal": round(qty * price, 2), "WarehouseCode": ROWS["Warehouses"][k % 3]["WarehouseCode"],
                    "LineStatus": "bost_Open",
                })
            net = round(sum(line["LineTotal"] for line in lines), 2)
            closed = rng.random() < 0.55
            for line in lines:
                line["LineStatus"] = "bost_Close" if closed else "bost_Open"
            total = round(net * 1.17, 2)
            out.append({
                "DocEntry": entry, "DocNum": 1000 + entry, "DocType": "dDocument_Items",
                "DocDate": date.isoformat(), "DocDueDate": (date + dt.timedelta(days=30)).isoformat(),
                "CardCode": party["CardCode"], "CardName": party["CardName"], "DocTotal": total,
                "VatSum": round(total - net, 2), "DocCurrency": "USD", "DocRate": 1.0,
                "DocumentStatus": "bost_Close" if closed else "bost_Open",
                "Cancelled": "tYES" if rng.random() < 0.03 else "tNO", "SalesPersonCode": party["SalesPersonCode"],
                "NumAtCard": None if n % 4 else f"PO-{entry}", "Comments": None,
                "U_Channel": channels[rng.randrange(len(channels))],
                "AddressExtension": {"ShipToCity": party["City"], "ShipToCountry": party["Country"]},
                "DocumentLines": lines,
                "DocumentInstallments": [{"DueDate": (date + dt.timedelta(days=30)).isoformat(),
                                          "Percentage": 100.0, "Total": total}],
            })
        return out

    ROWS["Orders"] = documents(orders, customers, 1)
    ROWS["Invoices"] = documents(int(orders * 0.8), customers, 1)
    ROWS["Quotations"] = documents(int(orders * 0.2), customers, 1)
    ROWS["DeliveryNotes"] = documents(int(orders * 0.5), customers, 1)
    ROWS["CreditNotes"] = documents(max(6, orders // 30), customers, 1)
    ROWS["PurchaseOrders"] = documents(max(20, orders // 4), suppliers, 1)
    ROWS["PurchaseInvoices"] = documents(max(15, orders // 5), suppliers, 1)

    def payments(source: List[dict]) -> List[dict]:
        out = []
        for n, doc in enumerate(source[::3], start=1):
            out.append({"DocEntry": n, "DocNum": 5000 + n, "DocDate": doc["DocDueDate"], "CardCode": doc["CardCode"],
                        "CashSum": 0.0, "TransferSum": doc["DocTotal"], "DocCurrency": "USD",
                        "PaymentInvoices": [{"DocEntry": doc["DocEntry"], "LineNum": 0, "SumApplied": doc["DocTotal"]}]})
        return out

    ROWS["IncomingPayments"] = payments(ROWS["Invoices"])
    ROWS["VendorPayments"] = payments(ROWS["PurchaseInvoices"])
    ROWS["ChartOfAccounts"] = [
        {"Code": "400000", "Name": "Revenue", "Balance": -812000.5, "AccountType": "at_Revenues"},
        {"Code": "500000", "Name": "Cost of Goods Sold", "Balance": 455000.0, "AccountType": "at_Expenses"},
        {"Code": "610000", "Name": "Salaries", "Balance": 190000.0, "AccountType": "at_Expenses"},
        {"Code": "120000", "Name": "Accounts Receivable", "Balance": 88000.25, "AccountType": "at_Other"},
    ]
    ROWS["JournalEntries"] = [
        {"JdtNum": n, "ReferenceDate": (start + dt.timedelta(days=n * 9)).isoformat(), "Memo": f"Month-end {n}",
         "JournalEntryLines": [
             {"Line_ID": 0, "AccountCode": "120000", "Debit": 1000.0 * n, "Credit": 0.0, "ShortName": "120000"},
             {"Line_ID": 1, "AccountCode": "400000", "Debit": 0.0, "Credit": 1000.0 * n, "ShortName": "400000"}]}
        for n in range(1, 41)]


seed()


# ── errors ──────────────────────────────────────────────────────────────────

class Refused(Exception):
    def __init__(self, status: int, code: int, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _error(version: str, status: int, code: int, message: str) -> JSONResponse:
    if version == "v1":
        body = {"error": {"code": code, "message": {"lang": "en-us", "value": message}}}
    else:
        body = {"error": {"code": str(code), "message": message}}
    return JSONResponse(body, status_code=status)


def _bad(message: str) -> Refused:
    return Refused(400, -1000, message)


# ── expressions ($filter, $apply, computed $select) ─────────────────────────

_TOKEN = re.compile(r"""
      (?P<ws>\s+)
    | (?P<str>'(?:[^']|'')*')
    | (?P<num>\d+(?:\.\d+)?)
    | (?P<word>\$?[A-Za-z_][A-Za-z0-9_]*)
    | (?P<sym>[(),/])
    """, re.X)

_COMPARE = {"eq", "ne", "gt", "ge", "lt", "le"}
_FUNCTIONS = {"startswith", "endswith", "contains", "substringof"}
_ARITHMETIC = {"add", "sub", "mul", "div"}


def _tokens(text: str) -> List[Tuple[str, str]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise _bad(f"Invalid query expression near '{text[pos:pos + 20]}'")
        if m.lastgroup != "ws":
            out.append((m.lastgroup, m.group(m.lastgroup)))
        pos = m.end()
    return out


def _date(value: Any) -> Optional[str]:
    """A date literal in any spelling the Service Layer accepts, as YYYY-MM-DD."""
    text = str(value)
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})", text)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


class _Value:
    """A compiled operand: a getter plus the column type it reads, if any."""

    def __init__(self, get: Callable[[Any], Any], edm: Optional[str] = None):
        self.get, self.edm = get, edm


class _Parser:
    """Recursive-descent parser for the Service Layer's filter grammar.
    `resolve(segments)` turns a property path into a `_Value`."""

    def __init__(self, text: str, resolve: Callable[[List[str]], _Value], arithmetic: bool):
        self.toks = _tokens(text)
        self.pos = 0
        self.resolve = resolve
        self.arithmetic = arithmetic

    def peek(self) -> Tuple[str, str]:
        return self.toks[self.pos] if self.pos < len(self.toks) else ("end", "")

    def take(self) -> Tuple[str, str]:
        tok = self.peek()
        self.pos += 1
        return tok

    def expect(self, text: str) -> None:
        if self.take()[1] != text:
            raise _bad(f"Invalid query expression: expected '{text}'")

    def word(self, *names: str) -> bool:
        kind, text = self.peek()
        return kind == "word" and text.lower() in names

    def parse(self) -> Callable[[Any], Any]:
        node = self.or_()
        if self.peek()[0] != "end":
            raise _bad(f"Invalid query expression near '{self.peek()[1]}'")
        return node.get

    def or_(self) -> _Value:
        left = self.and_()
        while self.word("or"):
            self.take()
            right, prev = self.and_(), left
            left = _Value(lambda row, a=prev, b=right: bool(a.get(row)) or bool(b.get(row)))
        return left

    def and_(self) -> _Value:
        left = self.not_()
        while self.word("and"):
            self.take()
            right, prev = self.not_(), left
            left = _Value(lambda row, a=prev, b=right: bool(a.get(row)) and bool(b.get(row)))
        return left

    def not_(self) -> _Value:
        if self.word("not"):
            self.take()
            inner = self.not_()
            return _Value(lambda row: not bool(inner.get(row)))
        return self.compare()

    def compare(self) -> _Value:
        left = self.sum_()
        kind, text = self.peek()
        if kind == "word" and text.lower() in _COMPARE:
            self.take()
            right = self.sum_()
            return _Value(_comparison(text.lower(), left, right))
        return left

    def sum_(self) -> _Value:
        left = self.product()
        while self.word("add", "sub"):
            op = self.take()[1].lower()
            self._arithmetic_allowed()
            right, prev = self.product(), left
            left = _Value(lambda row, a=prev, b=right, o=op: _arith(o, a.get(row), b.get(row)))
        return left

    def product(self) -> _Value:
        left = self.primary()
        while self.word("mul", "div"):
            op = self.take()[1].lower()
            self._arithmetic_allowed()
            right, prev = self.primary(), left
            left = _Value(lambda row, a=prev, b=right, o=op: _arith(o, a.get(row), b.get(row)))
        return left

    def _arithmetic_allowed(self) -> None:
        if not self.arithmetic:
            raise _bad("Arithmetic operators are not supported in this query")

    def primary(self) -> _Value:
        kind, text = self.take()
        if text == "(":
            inner = self.or_()
            self.expect(")")
            return inner
        if kind == "str":
            value = text[1:-1].replace("''", "'")
            return _Value(lambda row: value)
        if kind == "num":
            number = float(text) if "." in text else int(text)
            return _Value(lambda row: number)
        if kind != "word":
            raise _bad(f"Invalid query expression near '{text}'")
        lowered = text.lower()
        if lowered == "null":
            return _Value(lambda row: None)
        if lowered in ("true", "false"):
            return _Value(lambda row, v=lowered == "true": v)
        if lowered == "datetime" and self.peek()[0] == "str":
            value = self.take()[1][1:-1]
            return _Value(lambda row: value)
        if lowered in _FUNCTIONS and self.peek()[1] == "(":
            self.take()
            first = self.or_()
            self.expect(",")
            second = self.or_()
            self.expect(")")
            return _Value(_function(lowered, first, second))
        segments = [text]
        while self.peek()[1] == "/":
            self.take()
            kind, nxt = self.take()
            if kind != "word":
                raise _bad("Invalid property path")
            segments.append(nxt)
        return self.resolve(segments)


def _arith(op: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    if op == "add":
        return a + b
    if op == "sub":
        return a - b
    if op == "mul":
        return a * b
    return a / b if b else None


def _function(name: str, first: _Value, second: _Value) -> Callable[[Any], bool]:
    def run(row: Any) -> bool:
        a, b = first.get(row), second.get(row)
        if name == "substringof":
            a, b = b, a  # substringof('needle', Column)
        if a is None or b is None:
            return False
        a, b = str(a), str(b)
        if name == "startswith":
            return a.startswith(b)
        if name == "endswith":
            return a.endswith(b)
        return b in a
    return run


def _comparison(op: str, left: _Value, right: _Value) -> Callable[[Any], bool]:
    edm = left.edm or right.edm

    def norm(value: Any) -> Any:
        if value is None:
            return None
        short = _short(edm) if edm else None
        if short in ENUMS:
            for name, stored in ENUMS[short]:
                if value == name or value == stored:
                    return name
            return value
        if edm == "Edm.DateTime":
            return _date(value) or value
        if edm in ("Edm.Int32", "Edm.Double") and isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                return value
        return value

    def run(row: Any) -> bool:
        a, b = norm(left.get(row)), norm(right.get(row))
        if op == "eq":
            return a == b
        if op == "ne":
            return a != b
        if a is None or b is None:
            return False
        try:
            return {"gt": a > b, "ge": a >= b, "lt": a < b, "le": a <= b}[op]
        except TypeError:
            raise _bad("Operands of a comparison have incompatible types")
    return run


def _entity_resolver(entity_set: str) -> Callable[[List[str]], _Value]:
    type_name = ENTITY_SETS[entity_set][0]
    props = _props(type_name)

    def resolve(segments: List[str]) -> _Value:
        if len(segments) == 2 and segments[0] == entity_set:
            segments = segments[1:]
        if len(segments) != 1 or segments[0] not in props:
            raise _bad(f"Property '{'/'.join(segments)}' of '{type_name}' is invalid")
        name = segments[0]
        if _collection(props[name]):
            raise _bad(f"Property '{name}' of '{type_name}' is a collection and cannot be used here")
        return _Value(lambda row: row.get(name), props[name])
    return resolve


# ── members of a cross-join ─────────────────────────────────────────────────

def _member(name: str) -> Tuple[str, Dict[str, str], Callable[[], List[dict]]]:
    """(type name, properties, rows) of a cross-join member: an entity set or
    an entity set's collection."""
    head, _, tail = name.partition("/")
    if head not in ENTITY_SETS:
        raise _bad(f"Unrecognized resource path '{name}'")
    type_name = ENTITY_SETS[head][0]
    if not tail:
        return type_name, _props(type_name), lambda: ROWS[head]
    line_type = _collection(_props(type_name).get(tail, ""))
    if not line_type:
        raise _bad(f"Property '{tail}' of '{type_name}' is invalid")
    return line_type, _props(line_type), lambda: [line for row in ROWS[head] for line in row.get(tail) or []]


def _crossjoin_resolver(members: List[str], infos: Dict[str, Tuple[str, Dict[str, str], Any]]):
    def resolve(segments: List[str]) -> _Value:
        for size in (2, 1):
            member = "/".join(segments[:size])
            if len(segments) == size + 1 and member in infos:
                type_name, props, _ = infos[member]
                name = segments[size]
                if name not in props or _collection(props[name]):
                    raise _bad(f"Property '{name}' of '{type_name}' is invalid")
                return _Value(lambda row, m=member, n=name: row[m].get(n), props[name])
        raise _bad(f"Property '{'/'.join(segments)}' is invalid: qualify it with one of {', '.join(members)}")
    return resolve


def _split(text: str, seps: str) -> List[str]:
    out, depth, quoted, cur = [], 0, False, []
    for ch in text:
        if ch == "'":
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        if not quoted and depth == 0 and ch in seps:
            out.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    out.append("".join(cur))
    return [p.strip() for p in out if p.strip()]


def _and_clauses(text: str) -> List[str]:
    """Top-level `and` conjuncts of a filter (none when it has a top-level `or`)."""
    depth, quoted, parts, cur = 0, False, [], []
    words = re.split(r"(\s+)", text)
    for word in words:
        for ch in word:
            if ch == "'":
                quoted = not quoted
            elif not quoted and ch == "(":
                depth += 1
            elif not quoted and ch == ")":
                depth -= 1
        if not quoted and depth == 0 and word.lower() == "or":
            return [text]
        if not quoted and depth == 0 and word.lower() == "and":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(word)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _joined_rows(members: List[str], infos, filter_text: Optional[str]) -> List[Dict[str, dict]]:
    """Rows of a cross-join. Equality conditions between two members drive a
    hash join; the whole filter is then applied to what is left."""
    resolve = _crossjoin_resolver(members, infos)
    equalities = []
    for clause in (_and_clauses(filter_text) if filter_text else []):
        m = re.fullmatch(r"([\w/]+)\s+eq\s+([\w/]+)", clause.strip("() "))
        if not m:
            continue
        sides = []
        for path in m.groups():
            segments = path.split("/")
            member = next(("/".join(segments[:n]) for n in (2, 1)
                           if len(segments) == n + 1 and "/".join(segments[:n]) in infos), None)
            if member and segments[-1] in infos[member][1]:
                sides.append((member, segments[-1]))
        if len(sides) == 2 and sides[0][0] != sides[1][0]:
            equalities.append(sides)
    rows: List[Dict[str, dict]] = [{members[0]: r} for r in infos[members[0]][2]()]
    for member in members[1:]:
        candidates = infos[member][2]()
        link = next(((a, b) if a[0] == member else (b, a) for a, b in equalities
                     if (a[0] == member and b[0] in rows[0] if rows else False)
                     or (b[0] == member and a[0] in rows[0] if rows else False)), None)
        joined: List[Dict[str, dict]] = []
        if link:
            (_, mine), (other, theirs) = link
            index: Dict[Any, List[dict]] = {}
            for cand in candidates:
                index.setdefault(cand.get(mine), []).append(cand)
            for row in rows:
                for cand in index.get(row[other].get(theirs), []):
                    joined.append({**row, member: cand})
        else:
            if len(rows) * len(candidates) > 400_000:
                raise _bad("invalid $crossjoin query")
            joined = [{**row, member: cand} for row in rows for cand in candidates]
        rows = joined
    if filter_text:
        keep = _Parser(filter_text, resolve, arithmetic=True).parse()
        rows = [row for row in rows if keep(row)]
    return rows


# ── $apply ──────────────────────────────────────────────────────────────────

def _aggregate(method: str, values: List[Any]) -> Any:
    present = [v for v in values if v is not None]
    method = method.lower()
    if method == "countdistinct":
        return len(set(present))
    if not present:
        return None
    if method == "sum":
        return round(sum(present), 6)
    if method in ("average", "avg"):
        return round(sum(present) / len(present), 6)
    if method == "min":
        return min(present)
    if method == "max":
        return max(present)
    raise _bad(f"Aggregation method '{method}' is not supported")


def _apply(apply: str, rows: List[Any], resolve, members: Optional[List[str]], version: str) -> List[dict]:
    """Run `$apply` over `rows`. For a cross-join (`members` given) results
    are nested per member, as the Service Layer returns them."""
    groups: Optional[List[Tuple[str, List[str], _Value]]] = None
    aggregates: List[Tuple[Optional[str], str, Optional[_Value], Optional[str]]] = []
    for step in _split(apply, "/"):
        m = re.fullmatch(r"(\w+)\((.*)\)", step, re.DOTALL)
        if not m:
            raise _bad(f"Invalid $apply expression '{step}'")
        name, inner = m.group(1).lower(), m.group(2)
        if name == "filter":
            keep = _Parser(inner, resolve, arithmetic=members is not None).parse()
            rows = [r for r in rows if keep(r)]
        elif name == "groupby":
            parts = _split(inner, ",")
            if not parts or not (parts[0].startswith("(") and parts[0].endswith(")")):
                raise _bad("Invalid groupby expression")
            groups = []
            for column in _split(parts[0][1:-1], ","):
                segments = [s.strip() for s in column.split("/")]
                groups.append((column, segments, resolve(segments)))
            for part in parts[1:]:
                aggregates.extend(_aggregate_items(part, resolve, members))
        elif name == "aggregate":
            aggregates.extend(_aggregate_items(step, resolve, members))
        else:
            raise _bad(f"$apply transformation '{name}' is not supported")
    if groups is None and not aggregates:
        raise _bad("Invalid $apply expression")

    buckets: Dict[tuple, List[Any]] = {}
    order: List[tuple] = []
    for row in rows:
        key = tuple(g[2].get(row) for g in (groups or []))
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(row)
    if groups is None and not order:
        order, buckets = [()], {(): []}

    out: List[dict] = []
    for key in order:
        bucket = buckets[key]
        record: Dict[str, Any] = {}

        def put(owner: Optional[str], name: str, value: Any) -> None:
            if members is None:
                record[name] = value
            else:
                record.setdefault(owner or members[0], {})[name] = value

        for (column, segments, _), value in zip(groups or [], key):
            owner = "/".join(segments[:-1]) if members is not None else None
            put(owner, segments[-1], value)
        for owner, alias, operand, method in aggregates:
            if operand is None:
                put(owner, alias, len(bucket))
            else:
                put(owner, alias, _aggregate(method, [operand.get(r) for r in bucket]))
        if members is None and version == "v1":
            record = {"odata.id": None, **record}
        out.append(record)
    return out


def _aggregate_items(text: str, resolve, members: Optional[List[str]]):
    m = re.fullmatch(r"aggregate\((.*)\)", text.strip(), re.DOTALL | re.IGNORECASE)
    if not m:
        raise _bad(f"Invalid aggregate expression '{text}'")
    items = []
    for item in _split(m.group(1), ","):
        wrapped = re.fullmatch(r"([\w/]+)\((.+)\)", item, re.DOTALL)
        owner = None
        if wrapped and members is not None and wrapped.group(1) in members:
            owner, item = wrapped.group(1), wrapped.group(2).strip()
        count = re.fullmatch(r"(?:([\w/]+)/)?\$count\s+as\s+(\w+)", item, re.IGNORECASE)
        if count:
            items.append((count.group(1) or owner, count.group(2), None, None))
            continue
        plain = re.fullmatch(r"([\w/]+)\s+with\s+(\w+)\s+as\s+(\w+)", item, re.IGNORECASE)
        if not plain:
            raise _bad("Any aggregate expression that specifies an aggregation method must define an alias")
        path = plain.group(1).split("/")
        if owner:
            path = owner.split("/") + path
        elif members is not None:
            # The documented form wraps an aggregate in its entity set:
            # Orders(DocTotal with sum as Total). Nothing else is accepted.
            raise _bad("invalid $crossjoin query: write the aggregate as <EntitySet>(<Property> with "
                       "<method> as <Alias>)")
        items.append((owner, plain.group(3), resolve(path), plain.group(2)))
    return items


# ── sign-in ─────────────────────────────────────────────────────────────────

def _user(request: Request, version: str) -> str:
    """The Business One user a request runs as, or a 401."""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        token = STATE.tokens.get(header[7:].strip())
        if not token or token["expires"] < time.time():
            raise Refused(401, 301, "Invalid access token or token already expired.")
        company = request.headers.get("x-b1-companyid")
        if not company:
            raise Refused(400, -1000, "Header x-b1-companyid is required with an access token.")
        if company != COMPANY_ID or COMPANY_DB not in token["companies"]:
            raise Refused(401, 301, "The user is not bound to this company.")
        return token["b1_user"]
    session_id = request.cookies.get("B1SESSION")
    held = STATE.sessions.get(session_id or "")
    now = time.time()
    if not held or now - held["last_used"] > STATE.session_timeout_minutes * 60:
        STATE.sessions.pop(session_id or "", None)
        raise Refused(401, 301, "Invalid session or session already timeout.")
    held["last_used"] = now
    return held["user"]


def _authorize(user: str, entity_set: str) -> None:
    if entity_set in USERS[user]["denied"]:
        raise Refused(403, -5002, f"You are not permitted to perform this action on '{entity_set}'")


def _log(request: Request, user: Optional[str] = None, body: Optional[dict] = None) -> None:
    STATE.requests.append({
        "method": request.method, "path": unquote(request.url.path), "query": unquote(request.url.query or ""),
        "user": user, "prefer": request.headers.get("prefer"), "body": body,
    })
    del STATE.requests[:-500]


@app.post("/b1s/{version}/Login")
async def login(version: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    _log(request)
    user = USERS.get(str(body.get("UserName") or ""))
    if body.get("CompanyDB") != COMPANY_DB:
        return _error(version, 401, 100000002, "Fail to get DB Credentials from SLD: company database not found")
    if not user or not user["password"] or user["password"] != body.get("Password"):
        return _error(version, 401, 100000027, "Login failed: user name or password is incorrect")
    session_id = secrets.token_hex(18)
    STATE.sessions[session_id] = {"user": body["UserName"], "last_used": time.time()}
    STATE.logins += 1
    payload = {"SessionId": session_id, "Version": "1000280", "SessionTimeout": int(STATE.session_timeout_minutes)}
    if version == "v1":
        payload = {"odata.metadata": f"{request.base_url}b1s/v1/$metadata#B1Sessions/@Element", **payload}
    else:
        payload = {"@odata.context": f"{request.base_url}b1s/v2/$metadata#B1Sessions/$entity", **payload}
    response = JSONResponse(payload)
    response.set_cookie("B1SESSION", session_id, httponly=True)
    response.set_cookie("ROUTEID", ".node1", path="/b1s")
    return response


@app.post("/b1s/{version}/Logout")
async def logout(version: str, request: Request):
    _log(request)
    STATE.sessions.pop(request.cookies.get("B1SESSION") or "", None)
    STATE.logouts += 1
    return Response(status_code=204)


# ── $metadata ───────────────────────────────────────────────────────────────

def _metadata_xml(version: str) -> str:
    v4 = version != "v1"
    out = ['<?xml version="1.0" encoding="utf-8"?>']
    if v4:
        out.append('<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx">'
                   '<edmx:DataServices><Schema Namespace="SAPB1" xmlns="http://docs.oasis-open.org/odata/ns/edm">')
    else:
        out.append('<edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">'
                   '<edmx:DataServices xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" '
                   'm:DataServiceVersion="3.0"><Schema Namespace="SAPB1" '
                   'xmlns="http://schemas.microsoft.com/ado/2009/11/edm">')
    for name, members in ENUMS.items():
        out.append(f'<EnumType Name="{name}">')
        for position, (member, stored) in enumerate(members):
            if STATE.labels and v4:
                out.append(f'<Member Name="{member}" Value="{position}">'
                           f'<Annotation Term="SAPB1.ValidValue" String={quoteattr(stored)}/></Member>')
            else:
                out.append(f'<Member Name="{member}" Value={quoteattr(stored)}/>')
        out.append("</EnumType>")
    for name, spec in TYPES.items():
        tag = "EntityType" if spec.get("entity") else "ComplexType"
        out.append(f'<{tag} Name="{name}">')
        if spec.get("key"):
            out.append("<Key>" + "".join(f'<PropertyRef Name="{k}"/>' for k in spec["key"]) + "</Key>")
        for prop, edm, label in spec["props"]:
            nullable = ' Nullable="false"' if prop in (spec.get("key") or []) else ""
            if STATE.labels and v4 and label and not _collection(edm) and _short(edm) not in TYPES:
                out.append(f'<Property Name="{prop}" Type="{edm}"{nullable}>'
                           f'<Annotation Term="Common.Label" String={quoteattr(label)}/>'
                           f'<Annotation Term="SAPB1.ColumnName" String={quoteattr(prop)}/></Property>')
            else:
                out.append(f'<Property Name="{prop}" Type="{edm}"{nullable}/>')
        for nav, (target, pairs) in (spec.get("navs") or {}).items():
            if v4:
                out.append(f'<NavigationProperty Name="{nav}" Type="SAPB1.{target}">' + "".join(
                    f'<ReferentialConstraint Property="{p}" ReferencedProperty="{r}"/>' for p, r in pairs)
                    + "</NavigationProperty>")
            else:
                out.append(f'<NavigationProperty Name="{nav}" Relationship="SAPB1.FK_{name}_{target}" '
                           f'FromRole="{name}" ToRole="{target}"/>')
        out.append(f"</{tag}>")
    out.append('<Action Name="Close" IsBound="true"><Parameter Name="Document" Type="SAPB1.Document"/></Action>'
               if v4 else "")
    out.append('<EntityContainer Name="ServiceLayer">')
    for name, (type_name, label, table) in ENTITY_SETS.items():
        if STATE.labels and v4:
            out.append(f'<EntitySet Name="{name}" EntityType="SAPB1.{type_name}">'
                       f'<Annotation Term="Common.Label" String={quoteattr(label)}/>'
                       f'<Annotation Term="SAPB1.TableName" String={quoteattr(table)}/></EntitySet>')
        else:
            out.append(f'<EntitySet Name="{name}" EntityType="SAPB1.{type_name}"/>')
    out.append("</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>")
    return "".join(out)


# ── queries ─────────────────────────────────────────────────────────────────

def _options(query: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in _split_query(query):
        name, sep, value = part.partition("=")
        if sep:
            out[unquote(name).strip()] = unquote(value)
    return out


def _split_query(query: str) -> List[str]:
    """Split on '&' outside quoted literals (which arrive percent-encoded or raw)."""
    out, quoted, cur = [], False, []
    for ch in query:
        if ch == "'":
            quoted = not quoted
        if ch == "&" and not quoted:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [p for p in out if p]


def _page_size(request: Request) -> Tuple[int, Optional[str]]:
    m = re.search(r"odata\.maxpagesize\s*=\s*(\d+)", request.headers.get("prefer") or "", re.IGNORECASE)
    if m:
        return int(m.group(1)), f"odata.maxpagesize={m.group(1)}"
    custom = request.headers.get("b1s-pagesize")
    if custom and custom.isdigit():
        return int(custom), None
    return STATE.default_page_size, None


def _shape(entity_set: str, row: dict, select: Optional[List[str]], version: str) -> dict:
    type_name = ENTITY_SETS[entity_set][0]
    props = _props(type_name)
    names = select if select else list(props)
    out = {}
    for name in names:
        if name not in props:
            raise _bad(f"Property '{name}' of '{type_name}' is invalid")
        out[name] = _present(row.get(name), props[name], version)
    return out


def _present(value: Any, edm: str, version: str) -> Any:
    line_type = _collection(edm)
    if line_type:
        inner = _props(line_type)
        return [{k: _present(v, inner.get(k, "Edm.String"), version) for k, v in entry.items()} for entry in value or []]
    if _short(edm) in TYPES and isinstance(value, dict):
        inner = _props(_short(edm))
        return {k: _present(v, inner.get(k, "Edm.String"), version) for k, v in value.items()}
    if edm == "Edm.DateTime" and value is not None and version != "v1":
        return f"{value}T00:00:00Z"
    return value


def _order(rows: List[Any], orderby: str, resolve) -> List[Any]:
    for item in reversed(_split(orderby, ",")):
        words = item.split()
        getter = resolve([s for s in words[0].split("/")]).get
        descending = len(words) > 1 and words[1].lower() == "desc"
        rows = sorted(rows, key=lambda r: (getter(r) is None, getter(r) if getter(r) is not None else 0),
                      reverse=descending)
    return rows


def _paged(request: Request, version: str, rows: List[dict], opts: Dict[str, str], link_path: str,
           envelope: Dict[str, Any]) -> Response:
    """Apply $skip/$top, cut a page and add the next link."""
    try:
        skip = int(opts.get("$skip") or 0)
        top = int(opts["$top"]) if opts.get("$top") is not None else None
    except ValueError:
        raise _bad("$top and $skip must be non-negative integers")
    total = len(rows)
    rows = rows[skip:]
    if top is not None:
        rows = rows[:top]
    size, applied = _page_size(request)
    body: Dict[str, Any] = dict(envelope)
    if (opts.get("$inlinecount") or "").lower() == "allpages":
        body["odata.count"] = str(total)
    elif opts.get("$inlinecount") not in (None, "none"):
        raise _bad("$inlinecount must be allpages or none")
    if (opts.get("$count") or "").lower() == "true":
        body["@odata.count"] = total
    page = rows if size == 0 else rows[:size]
    body["value"] = page
    if size and len(rows) > size:
        nxt = dict(opts)
        nxt["$skip"] = str(skip + size)
        if top is not None:
            nxt["$top"] = str(top - size)
        link = f"/b1s/{version}/{link_path}?" + "&".join(f"{k}={quote(str(v), safe=chr(36) + '(),/ ' + chr(39))}"
                                                           for k, v in nxt.items())
        body["odata.nextLink" if version == "v1" else "@odata.nextLink"] = link
    headers = {"Preference-Applied": applied} if applied else {}
    return JSONResponse(body, headers=headers)


def _entity_query(request: Request, version: str, user: str, entity_set: str, opts: Dict[str, str]) -> Response:
    _authorize(user, entity_set)
    resolve = _entity_resolver(entity_set)
    rows = ROWS[entity_set]
    if opts.get("$filter"):
        keep = _Parser(opts["$filter"], resolve, arithmetic=False).parse()
        rows = [r for r in rows if keep(r)]
    if opts.get("$apply"):
        if not STATE.hana:
            raise Refused(501, -1000, "Aggregation is not supported on this server")
        return _paged(request, version, _apply(opts["$apply"], rows, resolve, None, version),
                      {k: v for k, v in opts.items() if k in ("$top", "$skip")}, entity_set,
                      _context(request, version, f"{entity_set}(aggregated)"))
    if opts.get("$orderby"):
        rows = _order(rows, opts["$orderby"], resolve)
    select = None
    if opts.get("$select") and opts["$select"].strip() != "*":
        select = [s.strip() for s in opts["$select"].split(",") if s.strip()]
    shaped = [_shape(entity_set, r, select, version) for r in rows]
    return _paged(request, version, shaped, opts, entity_set, _context(request, version, entity_set))


def _context(request: Request, version: str, what: str) -> Dict[str, Any]:
    if version == "v1":
        return {"odata.metadata": f"{request.base_url}b1s/v1/$metadata#{what}"}
    return {"@odata.context": f"{request.base_url}b1s/v2/$metadata#{what}"}


def _crossjoin(request: Request, version: str, user: str, members: List[str], opts: Dict[str, str],
               link_path: str) -> Dict[str, Any]:
    if not STATE.hana:
        raise Refused(501, -1000, "Cross-joins are not supported on this server")
    if len(members) < 2:
        raise _bad("invalid $crossjoin query")
    for member in members:
        _authorize(user, member.split("/")[0])
    infos = {m: _member(m) for m in members}
    if not opts.get("$expand") and not opts.get("$apply"):
        raise _bad("invalid $crossjoin query")
    resolve = _crossjoin_resolver(members, infos)
    if opts.get("$apply"):
        apply = opts["$apply"]
        first = _split(apply, "/")[0]
        join_filter = None
        m = re.fullmatch(r"filter\((.*)\)", first, re.DOTALL | re.IGNORECASE)
        if m:
            join_filter = m.group(1)
            apply = "/".join(_split(apply, "/")[1:])
        if opts.get("$filter"):
            join_filter = f"({join_filter}) and ({opts['$filter']})" if join_filter else opts["$filter"]
        rows = _joined_rows(members, infos, join_filter)
        if not apply:
            raise _bad("invalid $crossjoin query")
        return {"rows": _apply(apply, rows, resolve, members, version), "paging": {}}
    rows = _joined_rows(members, infos, opts.get("$filter"))
    if opts.get("$orderby"):
        rows = _order(rows, opts["$orderby"], resolve)
    selections: Dict[str, List[Tuple[str, Callable[[Any], Any]]]] = {}
    for item in _split(opts["$expand"], ","):
        m = re.fullmatch(r"([\w/]+)\(\s*\$select\s*=\s*(.+)\)", item, re.DOTALL)
        if not m or m.group(1) not in infos:
            raise _bad("invalid $crossjoin query: $expand must name each entity with ($select=...)")
        member = m.group(1)
        columns = []
        for column in _split(m.group(2), ","):
            alias = re.fullmatch(r"(.+?)\s+as\s+(\w+)", column, re.DOTALL | re.IGNORECASE)
            text, name = (alias.group(1), alias.group(2)) if alias else (column, column)

            def local(segments: List[str], member=member) -> _Value:
                return resolve(member.split("/") + segments if len(segments) == 1 else segments)
            columns.append((name, _Parser(text, local, arithmetic=True).parse()))
        selections[member] = columns
    shaped = [{member: {name: get(row) for name, get in columns} for member, columns in selections.items()}
              for row in rows]
    return {"rows": shaped, "paging": {k: v for k, v in opts.items() if k in ("$top", "$skip", "$inlinecount")}}


@app.post("/b1s/{version}/QueryService_PostQuery")
async def query_service(version: str, request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    try:
        user = _user(request, version)
        _log(request, user, body)
        if not STATE.hana:
            raise Refused(404, -1000, "Unrecognized resource path.")
        m = re.fullmatch(r"\$crossjoin\((.*)\)", str(body.get("QueryPath") or "").strip(), re.IGNORECASE)
        if not m:
            raise _bad("QueryPath must be a $crossjoin")
        members = [p.strip() for p in m.group(1).split(",") if p.strip()]
        opts = _options(str(body.get("QueryOption") or ""))
        result = _crossjoin(request, version, user, members, opts, "QueryService_PostQuery")
        response = _paged(request, version, result["rows"], result["paging"], "QueryService_PostQuery",
                          {"odata.metadata": "$metadata#Collection(Edm.ComplexType)"})
        return PlainTextResponse(response.body.decode(), headers={
            k: v for k, v in response.headers.items() if k.lower() == "preference-applied"})
    except Refused as e:
        return _error(version, e.status, e.code, e.message)


@app.get("/b1s/{version}/{path:path}")
async def read(version: str, path: str, request: Request):
    if version not in ("v1", "v2"):
        return JSONResponse({"error": "not found"}, status_code=404)
    raw_query = request.url.query or ""
    try:
        user = _user(request, version)
        _log(request, user)
        path = unquote(path).strip("/")
        if path == "$metadata":
            return Response(_metadata_xml(version), media_type="application/xml")
        if path == "":
            names = list(ENTITY_SETS)
            return JSONResponse({**_context(request, version, ""), "value": [
                {"name": n, "kind": "EntitySet", "url": n} for n in names]})
        opts = _options(raw_query)
        cross = re.fullmatch(r"\$crossjoin\((.*)\)", path, re.IGNORECASE)
        if cross:
            members = [p.strip() for p in cross.group(1).split(",") if p.strip()]
            if any("/" in m for m in members):
                raise _bad("invalid $crossjoin query")
            result = _crossjoin(request, version, user, members, opts, path)
            return _paged(request, version, result["rows"], result["paging"], path,
                          {"odata.metadata": "$metadata#Collection(Edm.ComplexType)"})
        if path.endswith("/$count"):
            entity_set = path[:-7]
            if entity_set not in ENTITY_SETS:
                raise Refused(404, -1000, "Unrecognized resource path.")
            _authorize(user, entity_set)
            rows = ROWS[entity_set]
            if opts.get("$filter"):
                keep = _Parser(opts["$filter"], _entity_resolver(entity_set), arithmetic=False).parse()
                rows = [r for r in rows if keep(r)]
            return PlainTextResponse(str(len(rows)))
        keyed = re.fullmatch(r"(\w+)\((.+)\)", path)
        if keyed and keyed.group(1) in ENTITY_SETS:
            entity_set = keyed.group(1)
            _authorize(user, entity_set)
            key_name = TYPES[ENTITY_SETS[entity_set][0]]["key"][0]
            raw = keyed.group(2).split("=", 1)[-1].strip()
            wanted: Any = raw[1:-1].replace("''", "'") if raw.startswith("'") else (int(raw) if raw.isdigit() else raw)
            row = next((r for r in ROWS[entity_set] if r.get(key_name) == wanted), None)
            if row is None:
                raise Refused(404, -2028, "No matching records found (ODBC -2028)")
            select = [s.strip() for s in opts["$select"].split(",")] if opts.get("$select") else None
            return JSONResponse({**_context(request, version, f"{entity_set}/$entity"),
                                 **_shape(entity_set, row, select, version)})
        if path not in ENTITY_SETS:
            raise Refused(404, -1000, "Unrecognized resource path.")
        unknown = [name for name in opts if name not in (
            "$filter", "$select", "$orderby", "$top", "$skip", "$apply", "$inlinecount", "$count", "$expand")]
        if unknown:
            raise _bad(f"Query option '{unknown[0]}' is not supported")
        return _entity_query(request, version, user, path, opts)
    except Refused as e:
        return _error(version, e.status, e.code, e.message)


# ── System Landscape Directory ──────────────────────────────────────────────

@app.get("/sld/sld0100.svc/GetOpenIDConnectProvider")
def sld_provider(request: Request):
    _log(request)
    discovery = f"{str(request.base_url).rstrip('/')}{REALM}/.well-known/openid-configuration"
    return {"d": {"GetOpenIDConnectProvider": {"DiscoveryUri": discovery}}}


@app.get("/sld/sld0100.svc/CurrentUserInfo")
def sld_current_user(request: Request):
    _log(request)
    header = request.headers.get("authorization") or ""
    token = STATE.tokens.get(header[7:].strip()) if header.lower().startswith("bearer ") else None
    if not token or token["expires"] < time.time():
        return JSONResponse({"error": {"code": "401", "message": {"value": "Unauthorized"}}}, status_code=401)
    bindings = [{"CompanyID": COMPANY_ID, "CompanySchemaName": name, "CompanyName": "OEC Computers",
                 "B1UserCode": token["b1_user"]} for name in token["companies"]]
    return {"d": {"CurrentUserInfo": {"UserName": token["subject"], "B1UserBindings": {"results": bindings}}}}


# ── authentication server (OpenID Connect) ──────────────────────────────────

def _issuer(request: Request) -> str:
    return f"{str(request.base_url).rstrip('/')}{REALM}"


@app.get(REALM + "/.well-known/openid-configuration")
def discovery(request: Request):
    _log(request)
    issuer = _issuer(request)
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/protocol/openid-connect/auth",
        "token_endpoint": f"{issuer}/protocol/openid-connect/token",
        "end_session_endpoint": f"{issuer}/protocol/openid-connect/logout",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
        "code_challenge_methods_supported": ["S256"],
    }


_LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>SAP Business One sign-in (mock)</title>
<style>body{{font-family:system-ui,sans-serif;background:#f4f6f8;margin:0;display:flex;min-height:100vh;
align-items:center;justify-content:center}}form{{background:#fff;padding:32px;border-radius:8px;width:320px;
box-shadow:0 1px 4px rgba(0,0,0,.15)}}h1{{font-size:18px;margin:0 0 4px}}p{{color:#667;font-size:13px;margin:0 0 20px}}
label{{display:block;font-size:13px;margin:12px 0 4px}}input{{width:100%;box-sizing:border-box;padding:8px;
border:1px solid #c5ccd3;border-radius:4px}}button{{margin-top:20px;width:100%;padding:10px;border:0;border-radius:4px;
background:#0a6ed1;color:#fff;font-size:14px}}.err{{color:#b00;font-size:13px;margin-top:12px}}</style></head>
<body><form method="post"><h1>SAP Business One</h1><p>Authentication server (mock)</p>
<label for="username">User name</label><input id="username" name="username" autofocus>
<label for="password">Password</label><input id="password" name="password" type="password">
<button id="kc-login" type="submit">Sign in</button>{error}</form></body></html>"""


def _authorize_error(params: dict) -> Optional[str]:
    if params.get("client_id") != WEB_CLIENT["client_id"]:
        return "Unknown client_id"
    if params.get("response_type") != "code":
        return "response_type must be code"
    if not str(params.get("redirect_uri") or "").startswith(("http://", "https://")):
        return "redirect_uri is required"
    return None


@app.get(REALM + "/protocol/openid-connect/auth")
def authorize_form(request: Request):
    _log(request)
    problem = _authorize_error(dict(request.query_params))
    if problem:
        return HTMLResponse(f"<h1>Invalid request</h1><p>{problem}</p>", status_code=400)
    return HTMLResponse(_LOGIN_PAGE.format(error=""))


@app.post(REALM + "/protocol/openid-connect/auth")
async def authorize_submit(request: Request):
    params = dict(request.query_params)
    problem = _authorize_error(params)
    if problem:
        return HTMLResponse(f"<h1>Invalid request</h1><p>{problem}</p>", status_code=400)
    form = dict(parse_qsl((await request.body()).decode()))
    account = IDP_USERS.get(form.get("username") or "")
    if not account or account["password"] != form.get("password"):
        return HTMLResponse(_LOGIN_PAGE.format(error='<div class="err">Invalid user name or password.</div>'),
                            status_code=401)
    code = secrets.token_urlsafe(24)
    STATE.codes[code] = {"subject": form["username"], "redirect_uri": params["redirect_uri"],
                         "challenge": params.get("code_challenge"), "expires": time.time() + 120}
    query = {"code": code}
    if params.get("state"):
        query["state"] = params["state"]
    sep = "&" if "?" in params["redirect_uri"] else "?"
    return RedirectResponse(params["redirect_uri"] + sep + urlencode(query), status_code=302)


def _issue(subject: str, b1_user: str, companies: List[str], refresh: bool) -> dict:
    access = secrets.token_urlsafe(32)
    STATE.tokens[access] = {"subject": subject, "b1_user": b1_user, "companies": list(companies),
                            "expires": time.time() + STATE.access_token_seconds}
    body = {"access_token": access, "token_type": "Bearer", "expires_in": int(STATE.access_token_seconds),
            "scope": "openid", "id_token": secrets.token_urlsafe(16)}
    if refresh:
        token = secrets.token_urlsafe(32)
        STATE.refresh_tokens[token] = {"subject": subject}
        body["refresh_token"] = token
        body["refresh_expires_in"] = 1800
    return body


def _client_credentials(request: Request, form: dict) -> Tuple[Optional[str], Optional[str]]:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("basic "):
        try:
            client_id, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            return unquote(client_id), unquote(secret)
        except Exception:
            return None, None
    return form.get("client_id"), form.get("client_secret")


@app.post(REALM + "/protocol/openid-connect/token")
async def token(request: Request):
    form = dict(parse_qsl((await request.body()).decode()))
    _log(request)
    grant = form.get("grant_type")
    client_id, secret = _client_credentials(request, form)

    def refused(error: str, description: str, status: int = 400) -> JSONResponse:
        return JSONResponse({"error": error, "error_description": description}, status_code=status)

    if grant == "client_credentials":
        if client_id != DAEMON_CLIENT["client_id"] or secret != DAEMON_CLIENT["client_secret"]:
            return refused("unauthorized_client", "Invalid client or Invalid client credentials", 401)
        STATE.token_grants.append("client_credentials")
        return _issue(client_id, DAEMON_CLIENT["b1_user"], [COMPANY_DB], refresh=False)
    if client_id != WEB_CLIENT["client_id"] or secret != WEB_CLIENT["client_secret"]:
        return refused("unauthorized_client", "Invalid client or Invalid client credentials", 401)
    if grant == "authorization_code":
        held = STATE.codes.pop(form.get("code") or "", None)
        if not held or held["expires"] < time.time():
            return refused("invalid_grant", "Code not valid")
        if held["redirect_uri"] != form.get("redirect_uri"):
            return refused("invalid_grant", "Incorrect redirect_uri")
        if held["challenge"]:
            verifier = form.get("code_verifier") or ""
            digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if digest != held["challenge"]:
                return refused("invalid_grant", "PKCE verification failed")
        account = IDP_USERS[held["subject"]]
        STATE.token_grants.append("authorization_code")
        return _issue(held["subject"], account["b1_user"], account["companies"], refresh=True)
    if grant == "refresh_token":
        held = STATE.refresh_tokens.pop(form.get("refresh_token") or "", None)
        if not held:
            return refused("invalid_grant", "Invalid refresh token")
        account = IDP_USERS[held["subject"]]
        STATE.token_grants.append("refresh_token")
        return _issue(held["subject"], account["b1_user"], account["companies"], refresh=True)
    return refused("unsupported_grant_type", "Unsupported grant_type")


@app.get("/health")
def health():
    return {"ok": True, "company": COMPANY_DB, "entity_sets": sorted(ENTITY_SETS)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8905)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--orders", type=int, default=420, help="how many sales orders to generate")
    ap.add_argument("--session-timeout", type=float, default=30.0, help="session idle timeout, minutes")
    ap.add_argument("--token-seconds", type=float, default=300.0, help="access token lifetime, seconds")
    ap.add_argument("--no-hana", action="store_true",
                    help="answer $apply, $crossjoin and the query service as a server without them")
    ap.add_argument("--labels", action="store_true",
                    help="send Common.Label and SAPB1.TableName annotations in v2 $metadata")
    args = ap.parse_args()
    if args.orders != 420:
        seed(args.orders)
    STATE.session_timeout_minutes = args.session_timeout
    STATE.access_token_seconds = args.token_seconds
    STATE.hana = not args.no_hana
    STATE.labels = args.labels
    print(f"SAP Business One mock: http://{args.host}:{args.port}  company={COMPANY_DB}  "
          f"users: manager/manager, sales/sales")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
