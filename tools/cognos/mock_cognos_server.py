#!/usr/bin/env python3
"""Simulated IBM Cognos Analytics REST service (`/api/v1`), stdlib only.

No Cognos Analytics server can be redistributed, so this serves the surface
`CognosClient` touches, with a content store, a small sales data set and a
query engine that really evaluates the report specifications it is sent.

  GET    /api/v1/session                     session info (sets the XSRF cookie)
  PUT    /api/v1/session                     log in: password, API key
  DELETE /api/v1/session                     log out
  GET    /api/v1/content                     root folders
  GET    /api/v1/content/{id}[?fields=]      one object (specification on request)
  GET    /api/v1/content/{id}/items          children the caller may see
  POST   /api/v1/content/{id}/items          create an object (a temporary report)
  DELETE /api/v1/content/{id}
  GET    /api/v1/modules                     data modules, data sets, uploaded files
  GET    /api/v1/modules/{id}/metadata       the module definition
  GET    /api/v1/datasources                 data server connections (admins)
  GET    /api/v1/reports/{id}/parameters     prompts of a report
  POST   /api/v1/reports/{id}/execute        async=false: output inline;
                                             async=true: an eventID to poll
  GET    /api/v1/executions/events/{id}      status + outputs of an async run
  GET    /api/v1/reports/outputs/{id}/content

The Mashup Service (report data service), which is how Cognos Analytics 11.x
and 12.0.x run a report over HTTP: set SYNC_EXECUTE_AVAILABLE = False (or
COGNOS_MOCK_VERSION=12.0 when run standalone) to take the three routes above
away, as on those versions.

  POST   /bi/v1/disp/rds/auth/logon          xmlData=<credentials>: sign in
  GET|POST /bi/v1/disp/rds/outputFormat/report/{id}/{XML|CSV}
  GET|POST /bi/v1/disp/rds/reportData/report/{id}?fmt=DataSet[&rowLimit=]
  GET    /bi/v1/disp/rds/sessionOutput/conversationID/{id}

Behaviour kept on purpose:
  - Every call but session creation needs the session key in
    `IBM-BA-Authorization` (or the `cam_passport` cookie); every write also
    needs `X-XSRF-Token` equal to the `XSRF-TOKEN` cookie.
  - Object permissions are enforced: an object the caller may not read is
    absent from listings and answers 404 directly.
  - A report run in XML returns a typed data set; CSV is UTF-16LE with tabs.
  - A synchronous run that outlasts `timeoutMs` answers 408; the caller is
    expected to run it asynchronously and poll.
  - Single sign-on: with SSO on, `GET /session` carrying
    `Authorization: Negotiate <token>` opens a session without a password.

Users (namespace "CognosEx"):
  admin / admin123   administrators + analysts, sees everything
  alice / alice123   analysts
  bob   / bob123     no group (Team content > Samples only, cannot see Restricted)
API keys: key-admin, key-alice.  SSO tokens: base64("<user>@EXAMPLE.COM").

Run:  python tools/cognos/mock_cognos_server.py   (port COGNOS_MOCK_PORT, default 9300)
"""
from __future__ import annotations

import base64
import copy
import datetime as dt
import json
import os
import random
import re
import secrets
import threading
from html import unescape as html_unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

API = "/api/v1"
NAMESPACES = {"CognosEx": "Cognos Example Directory"}
REPORT_NS = "http://developer.cognos.com/schemas/report/16.2/"

USERS = {
    "admin": {"password": "admin123", "name": "Administrator", "groups": {"admins", "analysts"}},
    "alice": {"password": "alice123", "name": "Alice Analyst", "groups": {"analysts"}},
    "bob": {"password": "bob123", "name": "Bob Viewer", "groups": set()},
}
API_KEYS = {"key-admin": "admin", "key-alice": "alice"}

# Switches a test flips to exercise the client's fallbacks.
PASSWORD_LOGIN_ENABLED = True   # False: the namespace only signs in through SSO / API keys
SSO_ENABLED = True
ENFORCE_XSRF = True
FLAT_FIELDS = False             # True: extra fields at the top level instead of under "fields"
SYNC_ENVELOPE = False           # True: a synchronous run answers a JSON envelope
PACKAGE_METADATA = False        # True: /modules/{id}/metadata also answers for packages
SPECIFICATION_READABLE = True   # False: report specifications cannot be read
ALLOW_CONTENT_CREATE = True     # False: nobody may save into My content
SYNC_EXECUTE_AVAILABLE = True   # False: the reports/execute route does not exist (404)
MASHUP_AVAILABLE = True         # False: nothing answers under /bi/v1/disp/rds (404)
MASHUP_XML_OUTPUT = True        # False: outputFormat serves no XML/CSV (only reportData works)
MASHUP_ASYNC = "receipt"        # async=MANUAL answers a "receipt" (202) or a "redirect" (303)
MASHUP_OWN_LOGON = False        # True: the service wants its own auth/logon, not the REST session
RDS = "/bi/v1/disp/rds"
CONVERSATIONS: dict = {}        # conversation id -> {"user":, "polls_left":, "output": (type, bytes)}
FAIL_METADATA_IDS: set = set()  # model ids whose metadata read answers 503 (a busy server)
REQUEST_LOG: list = []
_LOCK = threading.RLock()

SESSIONS: dict = {}     # session token -> {"user":, "xsrf":}
EXECUTIONS: dict = {}   # event id -> {"user":, "polls_left":, "output_id":, "status":}
OUTPUTS: dict = {}      # output id -> (content type, bytes, user)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def _build_data() -> dict:
    rnd = random.Random(20240501)
    lines = {
        "Camping Equipment": ["Tents", "Sleeping Bags", "Lanterns"],
        "Golf Equipment": ["Irons", "Putters", "Golf Accessories"],
        "Mountaineering Equipment": ["Rope", "Climbing Accessories"],
        "Outdoor Protection": ["Insect Repellents", "Sunscreen"],
        "Personal Accessories": ["Watches", "Eyewear"],
    }
    products, pid = [], 100
    for line, types in lines.items():
        for ptype in types:
            pid += 1
            products.append({
                "Product_ID": pid, "Product_name": f"{ptype} Pro {pid}", "Product_line": line,
                "Product_type": ptype, "Unit_price": round(rnd.uniform(8, 480), 2),
            })
    countries = ["Canada", "United States", "Germany", "France", "Japan", "Brazil"]
    segments = ["Department Store", "Outdoors Shop", "Sports Store", "Golf Shop"]
    customers = []
    for i in range(1, 31):
        customers.append({
            "Customer_ID": 5000 + i, "Customer_name": f"Retailer {i:02d}",
            "Country": countries[i % len(countries)], "Segment": segments[i % len(segments)],
        })
    orders = []
    start = dt.date(2023, 1, 1)
    for n in range(1, 601):
        product = rnd.choice(products)
        customer = rnd.choice(customers)
        qty = rnd.randint(1, 24)
        revenue = round(qty * product["Unit_price"], 2)
        orders.append({
            "Order_ID": 90000 + n,
            "Order_date": (start + dt.timedelta(days=rnd.randint(0, 729))).isoformat(),
            "Customer_ID": customer["Customer_ID"], "Product_ID": product["Product_ID"],
            "Quantity": qty, "Revenue": revenue, "Cost": round(revenue * rnd.uniform(0.45, 0.8), 2),
        })
    targets = [{"Country": c, "Year": y, "Target_revenue": 150000 + 10000 * i + (5000 if y == 2024 else 0)}
               for i, c in enumerate(countries) for y in (2023, 2024)]
    budget = [{"Product_line": line, "Budget_amount": 90000 + 7500 * i} for i, line in enumerate(lines)]
    compensation = [{"Employee": f"Executive {i}", "Salary": 200000 + 25000 * i} for i in range(1, 6)]
    return {"Orders": orders, "Customers": customers, "Products": products,
            "Targets": targets, "Budget": budget, "Compensation": compensation}


DATA = _build_data()


def _item(identifier, label, usage, datatype, aggregate="none", **extra):
    item = {"identifier": identifier, "label": label, "expression": identifier, "usage": usage,
            "datatype": datatype, "nullable": True, "regularAggregate": aggregate}
    item.update(extra)
    return {"queryItem": item}


SALES_MODULE = {
    "version": "12.0",
    "identifier": "Sales_Analytics",
    "label": "Sales Analytics",
    "description": "Order lines joined to customers and products. Revenue and cost are in USD.",
    "expressionLocale": "en-us",
    "dataRetrievalMode": "liveConnection",
    "useSpec": [{"identifier": "M1", "type": "database", "dataSourceOverride": {"originalCMSearchPath": "CAMID(\":\")/dataSource[@name='great_outdoors_warehouse']"}}],
    "querySubject": [
        {"identifier": "Orders", "label": "Orders", "description": "One row per order line.", "item": [
            _item("Order_ID", "Order ID", "identifier", "INTEGER"),
            _item("Order_date", "Order date", "attribute", "DATE", description="Date the order was placed."),
            _item("Customer_ID", "Customer ID", "identifier", "INTEGER", hidden=True),
            _item("Product_ID", "Product ID", "identifier", "INTEGER", hidden=True),
            _item("Quantity", "Quantity", "fact", "INTEGER", "total"),
            _item("Revenue", "Revenue", "fact", "DECIMAL(18,2)", "total", description="Invoiced amount in USD.",
                  format="{\"formatGroup\":{\"currencyFormat\":{\"currencyCode\":\"USD\"}}}"),
            _item("Cost", "Cost", "fact", "DECIMAL(18,2)", "total"),
        ]},
        {"identifier": "Customers", "label": "Customers", "description": "Retailers that buy from us.", "item": [
            _item("Customer_ID", "Customer ID", "identifier", "INTEGER"),
            _item("Customer_name", "Customer name", "attribute", "NVARCHAR(80)"),
            _item("Country", "Country", "attribute", "NVARCHAR(40)", description="Country of the retailer's head office."),
            _item("Segment", "Segment", "attribute", "NVARCHAR(40)"),
        ]},
        {"identifier": "Products", "label": "Products", "item": [
            _item("Product_ID", "Product ID", "identifier", "INTEGER"),
            _item("Product_name", "Product name", "attribute", "NVARCHAR(80)"),
            _item("Product_line", "Product line", "attribute", "NVARCHAR(40)"),
            _item("Product_type", "Product type", "attribute", "NVARCHAR(40)"),
            _item("Unit_price", "Unit price", "fact", "DECIMAL(18,2)", "average"),
        ]},
    ],
    "relationship": [
        {"identifier": "Orders_Customers", "label": "Orders to Customers",
         "left": {"ref": "Orders", "mincard": "one", "maxcard": "many"},
         "right": {"ref": "Customers", "mincard": "one", "maxcard": "one"},
         "link": [{"leftRef": "Customer_ID", "rightRef": "Customer_ID", "comparisonOperator": "equalTo"}]},
        {"identifier": "Orders_Products", "label": "Orders to Products",
         "left": {"ref": "Orders", "mincard": "one", "maxcard": "many"},
         "right": {"ref": "Products", "mincard": "one", "maxcard": "one"},
         "link": [{"leftRef": "Product_ID", "rightRef": "Product_ID", "comparisonOperator": "equalTo"}]},
    ],
    "calculation": [
        {"identifier": "Gross_profit", "label": "Gross profit", "usage": "fact", "datatype": "DECIMAL(18,2)",
         "regularAggregate": "total", "expression": "[Orders].[Revenue] - [Orders].[Cost]",
         "description": "Revenue minus cost."},
        {"identifier": "Margin_pct", "label": "Margin %", "usage": "fact", "datatype": "DOUBLE",
         "regularAggregate": "calculated",
         "expression": "total([Orders].[Revenue] - [Orders].[Cost]) / total([Orders].[Revenue])",
         "description": "Gross profit as a share of revenue."},
    ],
    "filter": [
        {"identifier": "Large_orders", "label": "Large orders", "expression": "[Orders].[Quantity] >= 10",
         "description": "Order lines of ten units or more."},
    ],
    "metadataTreeView": [{"folderItem": [{"ref": "Orders"}, {"ref": "Customers"}, {"ref": "Products"}]}],
}

TARGETS_MODULE = {
    "version": "12.0", "identifier": "Store_Targets", "label": "Store Targets",
    "description": "Yearly revenue targets by country (refreshed data set).",
    "querySubject": [{"identifier": "Targets", "label": "Targets", "item": [
        _item("Country", "Country", "attribute", "NVARCHAR(40)"),
        _item("Year", "Year", "attribute", "INTEGER"),
        _item("Target_revenue", "Target revenue", "fact", "DECIMAL(18,2)", "total"),
    ]}],
}

BUDGET_MODULE = {
    "version": "12.0", "identifier": "Budget_xlsx", "label": "Budget.xlsx",
    "querySubject": [{"identifier": "Budget", "label": "Budget", "item": [
        _item("Product_line", "Product line", "attribute", "NVARCHAR(40)"),
        _item("Budget_amount", "Budget amount", "fact", "DECIMAL(18,2)", "total"),
    ]}],
}

COMP_MODULE = {
    "version": "12.0", "identifier": "Executive_Compensation", "label": "Executive Compensation",
    "querySubject": [{"identifier": "Compensation", "label": "Compensation", "item": [
        _item("Employee", "Employee", "attribute", "NVARCHAR(80)"),
        _item("Salary", "Salary", "fact", "DECIMAL(18,2)", "total"),
    ]}],
}

# A published package: one namespace over the same warehouse, named the way
# report authors see it. Its query items are addressed [namespace].[subject].[item].
PACKAGE_NAMESPACE = "Sales (query)"
PACKAGE_MODEL = {
    "identifier": "GO_Sales_query", "label": "GO Sales (query)", "namespace": PACKAGE_NAMESPACE,
    "querySubject": [
        {"identifier": "Sales", "label": "Sales", "physical": "Orders", "item": [
            _item("Revenue", "Revenue", "fact", "DECIMAL(18,2)", "total"),
            _item("Quantity", "Quantity", "fact", "INTEGER", "total"),
            _item("Gross profit", "Gross profit", "fact", "DECIMAL(18,2)", "total",
                  expression="[Orders].[Revenue] - [Orders].[Cost]"),
            _item("Order date", "Order date", "attribute", "DATE", column="Order_date"),
        ]},
        {"identifier": "Products", "label": "Products", "physical": "Products", "item": [
            _item("Product line", "Product line", "attribute", "NVARCHAR(40)", column="Product_line"),
            _item("Product type", "Product type", "attribute", "NVARCHAR(40)", column="Product_type"),
            _item("Product", "Product", "attribute", "NVARCHAR(80)", column="Product_name"),
        ]},
        {"identifier": "Retailers", "label": "Retailers", "physical": "Customers", "item": [
            _item("Retailer country", "Retailer country", "attribute", "NVARCHAR(40)", column="Country"),
            _item("Retailer type", "Retailer type", "attribute", "NVARCHAR(40)", column="Segment"),
            _item("Retailer name", "Retailer name", "attribute", "NVARCHAR(80)", column="Customer_name"),
        ]},
    ],
    "relationship": SALES_MODULE["relationship"],
}

_PHYSICAL_RELATIONSHIPS = [
    ("Orders", "Customer_ID", "Customers", "Customer_ID"),
    ("Orders", "Product_ID", "Products", "Product_ID"),
]


def _report_xml(model_path, queries, pages, name="report"):
    """A report specification. `queries`: {name: {"items": [(name, expr, aggregate)],
    "filters": [(expr, use)], "summary_filters": [expr]}}; `pages`: [(kind, query, sort)]."""
    out = [f'<report xmlns="{REPORT_NS}" expressionLocale="en-us">',
           f"<modelPath>{xml_escape(model_path)}</modelPath>", "<queries>"]
    for qname, query in queries.items():
        out.append(f'<query name="{xml_escape(qname)}"><source><model/></source><selection>')
        for item_name, expr, aggregate in query["items"]:
            agg = f' aggregate="{aggregate}"' if aggregate else ""
            out.append(f'<dataItem name="{xml_escape(item_name)}"{agg}><expression>{xml_escape(expr)}</expression></dataItem>')
        out.append("</selection>")
        if query.get("filters"):
            out.append("<detailFilters>")
            for expr, use in query["filters"]:
                attr = f' use="{use}"' if use else ""
                out.append(f"<detailFilter{attr}><filterExpression>{xml_escape(expr)}</filterExpression></detailFilter>")
            out.append("</detailFilters>")
        out.append("</query>")
    out.append('</queries><layouts><layout><reportPages><page name="Page1"><pageBody><contents>')
    for kind, qname, sort in pages:
        out.append(f'<{kind} refQuery="{xml_escape(qname)}" name="{kind.title()}1">')
        if sort:
            out.append("<sortList>" + "".join(
                f'<sortItem refDataItem="{xml_escape(n)}" sortOrder="{o}"/>' for n, o in sort) + "</sortList>")
        out.append(f"</{kind}>")
    out.append("</contents></pageBody></page></reportPages></layout></layouts>")
    out.append(f"<reportName>{xml_escape(name)}</reportName></report>")
    return "".join(out)


def _dashboard_spec():
    return json.dumps({
        "name": "Sales Dashboard", "version": 1009,
        "dataSources": {"sources": [{"id": "model0001", "assetId": "iMODSALES", "type": "module",
                                     "name": "Sales Analytics"}]},
        "layout": {"type": "tab", "items": [{"id": "page1", "title": {"translationTable": {"Default": "Overview"}}}]},
        "widgets": {
            "w1": {"id": "w1", "type": "live", "visId": "com.ibm.vis.rave2bundlecolumn",
                   "name": {"translationTable": {"Default": "Revenue by product line"}},
                   "data": {"dataViews": [{"modelRef": "model0001", "dataItems": [
                       {"id": "d1", "itemId": "Products.Product_line", "itemLabel": "Product line"},
                       {"id": "d2", "itemId": "Orders.Revenue", "itemLabel": "Revenue", "aggregate": "sum"}]}]}},
            "w2": {"id": "w2", "type": "live", "visId": "com.ibm.vis.rave2line",
                   "name": {"translationTable": {"Default": "Gross profit over time"}},
                   "data": {"dataViews": [{"modelRef": "model0001", "dataItems": [
                       {"id": "d3", "itemId": "Orders.Order_date", "itemLabel": "Order date"},
                       {"id": "d4", "itemId": "Gross_profit", "itemLabel": "Gross profit", "aggregate": "sum"}]}]}},
            "w3": {"id": "w3", "type": "live", "visId": "summary",
                   "name": {"translationTable": {"Default": "Customers"}},
                   "data": {"dataViews": [{"modelRef": "model0001", "dataItems": [
                       {"id": "d5", "itemId": "Customers.Customer_name", "itemLabel": "Customer name",
                        "aggregate": "countdistinct"}]}]}},
        },
    })


OBJECTS: dict = {}


def _add(oid, otype, name, parent, *, owner="admin", readers=None, writers=("admins",), **extra):
    """`readers` None = everyone; else the groups (or "user:<id>") that may read."""
    OBJECTS[oid] = {"id": oid, "type": otype, "defaultName": name, "parent": parent, "owner": owner,
                    "readers": None if readers is None else set(readers), "writers": set(writers),
                    "modificationTime": "2026-03-14T09:30:00.000Z", "creationTime": "2025-11-02T08:00:00.000Z",
                    "version": 3, **extra}


def reset_content() -> None:
    """Rebuild the content store (drops anything a test created)."""
    with _LOCK:
        OBJECTS.clear()
        _add(".public_folders", "content", "Team content", None)
        for user in USERS:
            _add(f".my_folders_{user}", "folder", "My content", None, owner=user,
                 readers={f"user:{user}"}, writers={f"user:{user}"})
        _add("iFOLDSAMPLES", "folder", "Samples", ".public_folders", defaultDescription="Sample content.")
        _add("iFOLDMODELS", "folder", "Models", "iFOLDSAMPLES")
        _add("iFOLDREPORTS", "folder", "Reports", "iFOLDSAMPLES")
        _add("iFOLDRESTRICT", "folder", "Restricted", ".public_folders", readers={"admins"})
        _add("iFOLDARCHIVE", "folder", "Archive", "iFOLDSAMPLES", hidden=True)

        _add("iMODSALES", "module", "Sales Analytics", "iFOLDMODELS", module=SALES_MODULE,
             defaultDescription=SALES_MODULE["description"])
        _add("iPKGGOSALES", "package", "GO Sales (query)", "iFOLDMODELS", module=PACKAGE_MODEL,
             defaultDescription="Published sales package for reporting.")
        _add("iDSETTARGETS", "dataSet2", "Store Targets", "iFOLDMODELS", module=TARGETS_MODULE,
             defaultDescription=TARGETS_MODULE["description"])
        _add("iFILEBUDGET", "uploadedFile", "Budget.xlsx", "iFOLDMODELS", module=BUDGET_MODULE)
        _add("iMODCOMP", "module", "Executive Compensation", "iFOLDRESTRICT", module=COMP_MODULE,
             readers={"admins"})
        # Same name as the sample module, in another folder: names are not unique.
        _add("iMODSALESOLD", "module", "Sales Analytics", "iFOLDARCHIVE", module=TARGETS_MODULE)

        ns = PACKAGE_NAMESPACE
        _add("iREPREVLINE", "report", "Revenue by Product Line", "iFOLDREPORTS",
             defaultDescription="Revenue and gross profit for each product line.",
             specification=_report_xml(
                 "/content/folder[@name='Samples']/folder[@name='Models']/package[@name='GO Sales (query)']/model[@name='model']",
                 {"Query1": {"items": [
                     ("Product line", f"[{ns}].[Products].[Product line]", "none"),
                     ("Product type", f"[{ns}].[Products].[Product type]", "none"),
                     ("Revenue", f"[{ns}].[Sales].[Revenue]", "total"),
                     ("Gross profit", f"[{ns}].[Sales].[Gross profit]", "total"),
                     ("Quantity", f"[{ns}].[Sales].[Quantity]", "total")]}},
                 [("list", "Query1", [("Revenue", "descending")])], "Revenue by Product Line"))
        _add("iREPCOUNTRY", "report", "Orders by Country", "iFOLDREPORTS",
             defaultDescription="Order lines for the chosen countries.",
             specification=_report_xml(
                 'CAMID(":")/module[@storeID="iMODSALES"]',
                 {"Orders": {"items": [
                     ("Country", "[Customers].[Country]", "none"),
                     ("Customer name", "[Customers].[Customer_name]", "none"),
                     ("Order date", "[Orders].[Order_date]", "none"),
                     ("Revenue", "[Orders].[Revenue]", "total"),
                     ("Quantity", "[Orders].[Quantity]", "total")],
                     "filters": [("[Customers].[Country] in ?pCountry?", None),
                                 ("year([Orders].[Order_date]) = ?pYear?", "optional")]}},
                 [("list", "Orders", [("Country", "ascending"), ("Revenue", "descending")])], "Orders by Country"),
             parameters=[
                 {"name": "pCountry", "type": "parameterDefinitionSimple", "dataType": "xsdString",
                  "capabilities": ["multivalued", "discreteValue"], "modelFilterItem": "[Customers].[Country]"},
                 {"name": "pYear", "type": "parameterDefinitionSimple", "dataType": "xsdInt",
                  "capabilities": ["optional", "discreteValue"], "modelFilterItem": "[Orders].[Order_date]"},
             ])
        _add("iREPTOPCUST", "report", "Top Customers", "iFOLDREPORTS",
             specification=_report_xml(
                 'CAMID(":")/module[@storeID="iMODSALES"]',
                 {"ByCustomer": {"items": [
                     ("Customer name", "[Customers].[Customer_name]", "none"),
                     ("Segment", "[Customers].[Segment]", "none"),
                     ("Revenue", "[Orders].[Revenue]", "total"),
                     ("Gross profit", "[Gross_profit]", "total")]},
                  "BySegment": {"items": [
                      ("Segment", "[Customers].[Segment]", "none"),
                      ("Margin %", "[Margin_pct]", "calculated")]}},
                 [("list", "ByCustomer", [("Revenue", "descending")]), ("crosstab", "BySegment", None)],
                 "Top Customers"))
        _add("iREPSLOW", "report", "Yearly Rollup", "iFOLDREPORTS", simulated_seconds=120,
             defaultDescription="Full-history rollup; takes minutes to run.",
             specification=_report_xml(
                 'CAMID(":")/module[@storeID="iMODSALES"]',
                 {"Rollup": {"items": [
                     ("Year", "year([Orders].[Order_date])", "none"),
                     ("Revenue", "[Orders].[Revenue]", "total")]}},
                 [("list", "Rollup", [("Year", "ascending")])], "Yearly Rollup"))
        _add("iVIEWCANADA", "reportView", "Orders by Country - Canada", "iFOLDREPORTS", base="iREPCOUNTRY",
             saved_parameters={"pCountry": ["Canada"]})
        _add("iDASHSALES", "exploration", "Sales Dashboard", "iFOLDREPORTS", specification=_dashboard_spec(),
             defaultDescription="Revenue, profit and customer overview.")
        _add("iREPCOMP", "report", "Compensation Report", "iFOLDRESTRICT", readers={"admins"},
             specification=_report_xml(
                 'CAMID(":")/module[@storeID="iMODCOMP"]',
                 {"Q": {"items": [("Employee", "[Compensation].[Employee]", "none"),
                                  ("Salary", "[Compensation].[Salary]", "total")]}},
                 [("list", "Q", None)], "Compensation Report"))
        _add("iURLHELP", "URL", "Reporting guidelines", "iFOLDREPORTS")


reset_content()

DATASOURCES = [
    {"id": "iDSWAREHOUSE", "defaultName": "great_outdoors_warehouse", "type": "dataSource",
     "connections": [{"id": "iCONNWH", "defaultName": "great_outdoors_warehouse",
                      "connectionString": "jdbc:db2://warehouse.example.com:50000/GOSALESDW"}]},
]


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def _principals(user):
    return {f"user:{user}"} | set(USERS[user]["groups"])


def can_read(user, oid) -> bool:
    """Readable only when every ancestor is: a folder the caller cannot
    traverse hides everything under it."""
    while oid is not None:
        obj = OBJECTS.get(oid)
        if obj is None:
            return False
        if obj["readers"] is not None and not (obj["readers"] & _principals(user)):
            return False
        oid = obj["parent"]
    return True


def can_write(user, oid) -> bool:
    obj = OBJECTS.get(oid)
    return bool(obj) and bool(obj["writers"] & _principals(user))


def _search_path(oid) -> str:
    parts = []
    while oid is not None:
        obj = OBJECTS[oid]
        if obj["parent"] is None:
            parts.append("/content" if oid == ".public_folders" else f"CAMID(\"CognosEx:u:{obj['owner']}\")/folder[@name='My Folders']")
        else:
            parts.append(f"{obj['type']}[@name='{obj['defaultName']}']")
        oid = obj["parent"]
    return "/".join(reversed(parts))


def _ancestors(oid):
    chain = []
    cur = OBJECTS[oid]["parent"]
    while cur is not None:
        chain.append({"id": cur, "defaultName": OBJECTS[cur]["defaultName"], "type": OBJECTS[cur]["type"]})
        cur = OBJECTS[cur]["parent"]
    return list(reversed(chain))


def _public(obj, fields, user):
    owner = USERS.get(obj["owner"], {})
    out = {"id": obj["id"], "type": obj["type"], "defaultName": obj["defaultName"],
           "modificationTime": obj["modificationTime"], "version": obj["version"],
           "owner": [{"defaultName": owner.get("name", obj["owner"]), "type": "account"}],
           "links": [{"rel": "self", "href": f"{API}/content/{obj['id']}", "type": "application/json"}]}
    extra = {}
    for field in fields:
        if field == "defaultDescription" and obj.get("defaultDescription"):
            extra[field] = obj["defaultDescription"]
        elif field == "searchPath":
            extra[field] = _search_path(obj["id"])
        elif field == "ancestors":
            extra[field] = _ancestors(obj["id"])
        elif field == "creationTime":
            extra[field] = obj["creationTime"]
        elif field == "hidden":
            extra[field] = bool(obj.get("hidden"))
        elif field == "specification" and obj.get("specification") and SPECIFICATION_READABLE:
            extra[field] = obj["specification"]
        elif field == "base" and obj.get("base"):
            base = OBJECTS.get(obj["base"])
            if base and can_read(user, base["id"]):
                extra[field] = [{"id": base["id"], "type": base["type"], "defaultName": base["defaultName"]}]
        elif field == "permissions":
            perms = ["read", "traverse"] + (["execute"] if obj["type"] in ("report", "reportView") else [])
            extra[field] = perms + (["write"] if can_write(user, obj["id"]) else [])
    if FLAT_FIELDS:
        out.update(extra)
    elif extra:
        out["fields"] = extra
    return out


# ---------------------------------------------------------------------------
# Expression language (the subset report queries use)
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"""
    \s*(?:
      (?P<ref>\[[^\]]*\](?:\.\[[^\]]*\])*)
     |(?P<str>'(?:[^']|'')*')
     |(?P<num>\d+(?:\.\d+)?)
     |(?P<param>\?[A-Za-z_][\w ]*\?)
     |(?P<op><>|!=|<=|>=|=|<|>|\+|-|\*|/|\(|\)|,)
     |(?P<word>[A-Za-z_][A-Za-z_0-9]*)
    )""", re.X)

AGGREGATES = {"total", "count", "average", "minimum", "maximum"}
SCALARS = {"year", "month", "upper", "lower", "abs", "round", "trim"}


class QueryError(Exception):
    pass


def tokenize(text):
    pos, out = 0, []
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise QueryError(f"QE-DEF-0260 Parsing error before or near position {pos} of: \"{text}\"")
        pos = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


class Parser:
    """Precedence: or < and < not < comparison < + - < * / < unary < primary."""

    def __init__(self, text):
        self.tokens = tokenize(text)
        self.i = 0
        self.text = text

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self, value=None):
        kind, val = self.peek()
        if kind is None or (value is not None and (val or "").lower() != value):
            raise QueryError(f"QE-DEF-0260 Parsing error near \"{val}\" in: \"{self.text}\"")
        self.i += 1
        return kind, val

    def word(self, value):
        kind, val = self.peek()
        if kind == "word" and val.lower() == value:
            self.i += 1
            return True
        return False

    def parse(self):
        node = self.p_or()
        if self.i != len(self.tokens):
            raise QueryError(f"QE-DEF-0260 Parsing error near \"{self.peek()[1]}\" in: \"{self.text}\"")
        return node

    def p_or(self):
        node = self.p_and()
        while self.word("or"):
            node = ("or", node, self.p_and())
        return node

    def p_and(self):
        node = self.p_not()
        while self.word("and"):
            node = ("and", node, self.p_not())
        return node

    def p_not(self):
        if self.word("not"):
            return ("not", self.p_not())
        return self.p_cmp()

    def p_cmp(self):
        left = self.p_add()
        kind, val = self.peek()
        if kind == "op" and val in ("=", "<>", "!=", "<", "<=", ">", ">="):
            self.i += 1
            return ("cmp", val, left, self.p_add())
        negate = False
        save = self.i
        if self.word("not"):
            negate = True
        if self.word("in"):
            if self.peek()[0] == "param":
                node = ("in", left, [("param", self.take()[1].strip("?"))])
            else:
                self.take("(")
                values = [self.p_add()]
                while self.peek() == ("op", ","):
                    self.i += 1
                    values.append(self.p_add())
                self.take(")")
                node = ("in", left, values)
            return ("not", node) if negate else node
        if self.word("between"):
            low = self.p_add()
            if not self.word("and"):
                raise QueryError(f"QE-DEF-0260 Parsing error: 'and' expected in: \"{self.text}\"")
            node = ("between", left, low, self.p_add())
            return ("not", node) if negate else node
        if self.word("like"):
            node = ("like", left, self.p_add())
            return ("not", node) if negate else node
        if negate:
            self.i = save
        if self.word("is"):
            neg = self.word("not")
            if not (self.word("null") or self.word("missing")):
                raise QueryError(f"QE-DEF-0260 Parsing error: 'null' expected in: \"{self.text}\"")
            node = ("isnull", left)
            return ("not", node) if neg else node
        return left

    def p_add(self):
        node = self.p_mul()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            node = ("arith", op, node, self.p_mul())
        return node

    def p_mul(self):
        node = self.p_unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            node = ("arith", op, node, self.p_unary())
        return node

    def p_unary(self):
        if self.peek() == ("op", "-"):
            self.i += 1
            return ("arith", "-", ("lit", 0), self.p_unary())
        return self.p_primary()

    def p_primary(self):
        kind, val = self.peek()
        if kind == "ref":
            self.i += 1
            return ("ref", tuple(part[1:-1] for part in re.findall(r"\[[^\]]*\]", val)))
        if kind == "str":
            self.i += 1
            return ("lit", val[1:-1].replace("''", "'"))
        if kind == "num":
            self.i += 1
            return ("lit", float(val) if "." in val else int(val))
        if kind == "param":
            self.i += 1
            return ("param", val.strip("?"))
        if kind == "op" and val == "(":
            self.i += 1
            node = self.p_or()
            self.take(")")
            return node
        if kind == "word":
            name = val.lower()
            self.i += 1
            if name in ("null", "missing"):
                return ("lit", None)
            if self.peek() == ("op", "("):
                self.i += 1
                distinct = self.word("distinct")
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.p_or())
                    while self.peek() == ("op", ","):
                        self.i += 1
                        args.append(self.p_or())
                self.take(")")
                if name in AGGREGATES:
                    if len(args) != 1:
                        raise QueryError(f"QE-DEF-0261 '{name}' takes one argument.")
                    return ("agg", "count_distinct" if (name == "count" and distinct) else name, args[0])
                if name in SCALARS:
                    return ("call", name, args)
                raise QueryError(f"QE-DEF-0261 The function '{val}' is not recognized.")
        raise QueryError(f"QE-DEF-0260 Parsing error near \"{val}\" in: \"{self.text}\"")


def has_aggregate(node) -> bool:
    if not isinstance(node, tuple):
        return False
    if node[0] == "agg":
        return True
    return any(has_aggregate(child) if isinstance(child, tuple)
               else any(has_aggregate(c) for c in child) if isinstance(child, list) else False
               for child in node[1:])


def refs_in(node, out):
    if isinstance(node, tuple):
        if node[0] == "ref":
            out.append(node[1])
        for child in node[1:]:
            if isinstance(child, tuple):
                refs_in(child, out)
            elif isinstance(child, list):
                for c in child:
                    refs_in(c, out)
    return out


def _like(value, pattern):
    if value is None or pattern is None:
        return False
    regex = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in str(pattern))
    return re.fullmatch(regex, str(value), re.S) is not None


def _aggregate(kind, values):
    values = [v for v in values if v is not None]
    if kind == "count":
        return len(values)
    if kind == "count_distinct":
        return len(set(values))
    if not values:
        return None
    if kind == "total":
        return round(sum(values), 6)
    if kind == "average":
        return sum(values) / len(values)
    if kind == "minimum":
        return min(values)
    if kind == "maximum":
        return max(values)
    raise QueryError(f"QE-DEF-0261 Unknown aggregate '{kind}'.")


class Evaluator:
    def __init__(self, resolve_ref, params):
        self.resolve_ref = resolve_ref   # ref tuple -> ("col", key) | ("expr", ast)
        self.params = params

    def param(self, name, many=False):
        if name not in self.params or self.params[name] in (None, []):
            raise QueryError(f"RSV-PRM-0001 A value is required for the parameter '{name}'.")
        values = self.params[name]
        values = values if isinstance(values, list) else [values]
        return values if many else values[0]

    def row(self, node, row, group=None):
        """Value of `node` for one row; aggregates read `group` (the rows of the row's group)."""
        kind = node[0]
        if kind == "lit":
            return node[1]
        if kind == "param":
            return self.param(node[1])
        if kind == "ref":
            target = self.resolve_ref(node[1])
            return row.get(target[1]) if target[0] == "col" else self.row(target[1], row, group)
        if kind == "agg":
            if group is None:
                raise QueryError("QE-DEF-0459 An aggregate cannot be used in a detail filter.")
            return _aggregate(node[1], [self.row(node[2], r) for r in group])
        if kind == "arith":
            a, b = self.row(node[2], row, group), self.row(node[3], row, group)
            if a is None or b is None:
                return None
            if node[1] == "+":
                return a + b
            if node[1] == "-":
                return a - b
            if node[1] == "*":
                return a * b
            return None if b == 0 else a / b
        if kind == "call":
            args = [self.row(a, row, group) for a in node[2]]
            value = args[0] if args else None
            if value is None:
                return None
            if node[1] == "year":
                return int(str(value)[:4])
            if node[1] == "month":
                return int(str(value)[5:7])
            if node[1] == "upper":
                return str(value).upper()
            if node[1] == "lower":
                return str(value).lower()
            if node[1] == "trim":
                return str(value).strip()
            if node[1] == "abs":
                return abs(value)
            if node[1] == "round":
                return round(value, int(args[1]) if len(args) > 1 else 0)
        if kind == "cmp":
            a, b = self.row(node[2], row, group), self.row(node[3], row, group)
            if a is None or b is None:
                return False
            a, b = _coerce(a, b)
            return {"=": a == b, "<>": a != b, "!=": a != b, "<": a < b, "<=": a <= b,
                    ">": a > b, ">=": a >= b}[node[1]]
        if kind == "in":
            value = self.row(node[1], row, group)
            options = []
            for opt in node[2]:
                options.extend(self.param(opt[1], many=True) if opt[0] == "param" else [self.row(opt, row, group)])
            return any(_coerce(value, o)[0] == _coerce(value, o)[1] for o in options if value is not None)
        if kind == "between":
            value = self.row(node[1], row, group)
            low, high = self.row(node[2], row, group), self.row(node[3], row, group)
            if value is None or low is None or high is None:
                return False
            return _coerce(value, low)[0] >= _coerce(value, low)[1] and _coerce(value, high)[0] <= _coerce(value, high)[1]
        if kind == "like":
            return _like(self.row(node[1], row, group), self.row(node[2], row, group))
        if kind == "isnull":
            return self.row(node[1], row, group) is None
        if kind == "and":
            return bool(self.row(node[1], row, group)) and bool(self.row(node[2], row, group))
        if kind == "or":
            return bool(self.row(node[1], row, group)) or bool(self.row(node[2], row, group))
        if kind == "not":
            return not self.row(node[1], row, group)
        raise QueryError(f"QE-DEF-0261 Unsupported expression node '{kind}'.")


def _coerce(a, b):
    """Compare a number with a numeric string the way a prompt value arrives."""
    if isinstance(a, (int, float)) and isinstance(b, str):
        try:
            return a, float(b)
        except ValueError:
            return str(a), b
    if isinstance(b, (int, float)) and isinstance(a, str):
        try:
            return float(a), b
        except ValueError:
            return a, str(b)
    return a, b


# ---------------------------------------------------------------------------
# Query engine
# ---------------------------------------------------------------------------

def _model_for(model_path, user):
    """The content object a report's modelPath names."""
    m = re.search(r'storeID\("([^"]+)"\)|@storeID="([^"]+)"', model_path or "")
    target = None
    if m:
        target = OBJECTS.get(m.group(1) or m.group(2))
    else:
        names = re.findall(r"(\w+)\[@name='([^']*)'\]", model_path or "")
        names = [(t, n) for t, n in names if t != "model"]
        if names:
            wanted_type, wanted_name = names[-1]
            target = next((o for o in OBJECTS.values()
                           if o["type"] == wanted_type and o["defaultName"] == wanted_name), None)
    if target is None or "module" not in target or not can_read(user, target["id"]):
        raise QueryError("RSV-SRV-0040 The model or package referenced by the report cannot be accessed.")
    return target["module"]


def _physical(model, subject):
    return subject.get("physical") or subject["identifier"]


def _make_resolver(model):
    subjects = {s["identifier"]: s for s in model.get("querySubject", [])}
    calcs = {c["identifier"]: c for c in model.get("calculation", [])}
    filters = {f["identifier"]: f for f in model.get("filter", [])}
    namespace = model.get("namespace")
    used_tables = set()

    def inner_resolver(ref):
        # Physical references inside a package item's own expression.
        if len(ref) == 2 and ref[0] in DATA:
            used_tables.add(ref[0])
            return ("col", (ref[0], ref[1]))
        raise QueryError(f"QE-DEF-0359 The query contains a reference to at least one object '{_fmt(ref)}' that does not exist.")

    def resolve(ref):
        parts = list(ref)
        if namespace:
            if len(parts) != 3 or parts[0] != namespace:
                raise QueryError(f"QE-DEF-0359 The query contains a reference to at least one object '{_fmt(ref)}' that does not exist.")
            parts = parts[1:]
        if len(parts) == 1:
            if parts[0] in calcs:
                return ("expr", Parser(calcs[parts[0]]["expression"]).parse())
            if parts[0] in filters:
                return ("expr", Parser(filters[parts[0]]["expression"]).parse())
        if len(parts) == 2 and parts[0] in subjects:
            subject = subjects[parts[0]]
            for wrapper in subject["item"]:
                item = wrapper["queryItem"]
                if item["identifier"] == parts[1]:
                    table = _physical(model, subject)
                    if namespace and item.get("expression", item["identifier"]) != item["identifier"]:
                        ast = Parser(item["expression"]).parse()
                        return ("expr", _rebind(ast, inner_resolver))
                    used_tables.add(table)
                    return ("col", (table, item.get("column") or item["identifier"]))
        raise QueryError(f"QE-DEF-0359 The query contains a reference to at least one object '{_fmt(ref)}' that does not exist.")

    def usage(ref):
        parts = list(ref)[1:] if namespace else list(ref)
        if len(parts) == 1 and parts[0] in calcs:
            return calcs[parts[0]]
        if len(parts) == 2 and parts[0] in subjects:
            for wrapper in subjects[parts[0]]["item"]:
                if wrapper["queryItem"]["identifier"] == parts[1]:
                    return wrapper["queryItem"]
        return {}

    return resolve, usage, used_tables


def _rebind(ast, resolver):
    """Resolve refs of a nested expression now, so they do not go back through
    the package-level resolver."""
    if not isinstance(ast, tuple):
        return ast
    if ast[0] == "ref":
        target = resolver(ast[1])
        return ("colref", target[1])
    return tuple(_rebind(c, resolver) if isinstance(c, tuple)
                 else [_rebind(x, resolver) for x in c] if isinstance(c, list) else c for c in ast)


def _fmt(ref):
    return ".".join(f"[{p}]" for p in ref)


def _joined_rows(tables):
    """Rows over the physical tables a query touches, joined along the
    warehouse relationships. Cross joins are refused, as the engine does."""
    tables = set(tables)
    if not tables:
        return [{}]
    if len(tables) == 1:
        (only,) = tables
        return [{(only, k): v for k, v in row.items()} for row in DATA[only]]
    if "Orders" not in tables:
        tables.add("Orders")   # dimensions only meet through the fact table
    unknown = tables - {"Orders", "Customers", "Products"}
    if unknown:
        raise QueryError("RQP-DEF-0103 Cross joins (between query subjects: "
                         + ", ".join(sorted(tables)) + ") are not permitted for the user who has the identity '{All Authenticated Users}'.")
    rows = [{("Orders", k): v for k, v in row.items()} for row in DATA["Orders"]]
    for left, lcol, right, rcol in _PHYSICAL_RELATIONSHIPS:
        if right not in tables:
            continue
        index = {r[rcol]: r for r in DATA[right]}
        for row in rows:
            match = index.get(row[(left, lcol)])
            if match:
                row.update({(right, k): v for k, v in match.items()})
    return rows


def _colref_eval(evaluator):
    base_row = evaluator.row

    def row(node, r, group=None):
        if isinstance(node, tuple) and node[0] == "colref":
            return r.get(node[1])
        return base_row(node, r, group)

    evaluator.row = row
    return evaluator


def run_specification(spec_xml, params, user, query_name=None):
    """Evaluate a report specification; returns (columns, rows) for its first
    list (or the named query). columns: [(name, xs type)]."""
    # Stdlib parser (the simulator has no dependencies): refuse the constructs
    # XML attacks need, and anything oversized, before parsing.
    if len(spec_xml) > 2_000_000 or "<!DOCTYPE" in spec_xml or "<!ENTITY" in spec_xml:
        raise QueryError("RSV-VAL-0002 Invalid report specification: document type declarations are not accepted.")
    try:
        root = ET.fromstring(spec_xml)
    except ET.ParseError as exc:
        raise QueryError(f"RSV-VAL-0002 Invalid report specification: {exc}") from exc
    ns = {"r": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {"r": ""}

    def find(node, path):
        return node.find(path, ns) if ns["r"] else node.find(path.replace("r:", ""))

    def findall(node, path):
        return node.findall(path, ns) if ns["r"] else node.findall(path.replace("r:", ""))

    model_path = (find(root, "r:modelPath").text or "") if find(root, "r:modelPath") is not None else ""
    model = _model_for(model_path, user)
    queries = {q.get("name"): q for q in findall(root, "r:queries/r:query")}
    if not queries:
        raise QueryError("RSV-VAL-0004 The report has no query.")
    sort = []
    container = None
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag in ("list", "crosstab") and node.get("refQuery") in queries \
                and (query_name is None or node.get("refQuery") == query_name):
            container = node
            break
    if query_name is None:
        query_name = container.get("refQuery") if container is not None else next(iter(queries))
    if query_name not in queries:
        raise QueryError(f"RSV-VAL-0010 The query '{query_name}' does not exist in the report.")
    query = queries[query_name]
    if container is not None:
        sort = [(s.get("refDataItem"), s.get("sortOrder", "ascending"))
                for s in container.iter() if s.tag.split("}")[-1] == "sortItem"]

    resolve, usage, used_tables = _make_resolver(model)
    evaluator = _colref_eval(Evaluator(resolve, params))
    selection = find(query, "r:selection")
    auto_summary = (selection.get("autoSummary", "true") != "false") if selection is not None else True

    items = []
    for node in findall(query, "r:selection/r:dataItem"):
        expr = (find(node, "r:expression").text or "").strip()
        ast = Parser(expr).parse()
        info = usage(ast[1]) if ast[0] == "ref" else {}
        aggregate = node.get("aggregate")
        if aggregate in (None, "automatic"):
            aggregate = info.get("regularAggregate", "none") if info.get("usage") == "fact" else "none"
        if aggregate == "calculated" or has_aggregate(_expand(ast, resolve)):
            mode = "calculated"
        elif aggregate == "none":
            mode = "group"
        else:
            mode = aggregate
        items.append({"name": node.get("name"), "ast": ast, "mode": mode,
                      "datatype": info.get("datatype"), "sort": node.get("sort")})
    if not items:
        raise QueryError("RSV-VAL-0004 The query has no data items.")
    names = [i["name"] for i in items]
    if len(set(names)) != len(names):
        raise QueryError("RSV-VAL-0032 Data item names must be unique within a query.")

    detail_filters = []
    for node in findall(query, "r:detailFilters/r:detailFilter"):
        text = (find(node, "r:filterExpression").text or "").strip()
        ast = Parser(text).parse()
        if node.get("use") == "optional":
            wanted = _params_in(ast)
            if any(params.get(p) in (None, []) for p in wanted):
                continue
        detail_filters.append(ast)
    summary_filters = [Parser((find(node, "r:filterExpression").text or "").strip()).parse()
                       for node in findall(query, "r:summaryFilters/r:summaryFilter")]

    # Touch every reference once so the set of tables is known before joining.
    for ast in [i["ast"] for i in items] + detail_filters:
        _expand(ast, resolve)
    rows = _joined_rows(used_tables)
    for ast in detail_filters:
        rows = [r for r in rows if evaluator.row(ast, r)]

    group_items = [i for i in items if i["mode"] == "group"]
    if not auto_summary:
        result = [{i["name"]: evaluator.row(i["ast"], r, [r]) for i in items} for r in rows]
    else:
        groups: dict = {}
        for r in rows:
            key = tuple(evaluator.row(i["ast"], r) for i in group_items)
            groups.setdefault(key, []).append(r)
        if not group_items and not groups:
            groups[()] = []
        result = []
        for key, members in groups.items():
            out = {}
            for i in items:
                if i["mode"] == "group":
                    out[i["name"]] = key[group_items.index(i)]
                elif i["mode"] == "calculated":
                    out[i["name"]] = evaluator.row(_expand(i["ast"], resolve), members[0] if members else {}, members)
                else:
                    out[i["name"]] = _aggregate(i["mode"], [evaluator.row(i["ast"], r) for r in members])
            result.append(out)

    if summary_filters:
        def item_resolver(ref):
            if len(ref) == 1 and ref[0] in names:
                return ("col", ref[0])
            raise QueryError(f"QE-DEF-0359 The summary filter references '{_fmt(ref)}', which is not a data item of the query.")
        summary_eval = Evaluator(item_resolver, params)
        for ast in summary_filters:
            result = [r for r in result if summary_eval.row(ast, r)]

    sort = sort or [(i["name"], i["sort"]) for i in items if i["sort"]]
    for name, order in reversed(sort):
        if name not in names:
            raise QueryError(f"RSV-VAL-0010 The sort item '{name}' is not a data item of the query.")
        result.sort(key=lambda r: (r[name] is None, r[name] if r[name] is not None else 0),
                    reverse=(order == "descending"))

    limit = None
    for node in query.iter():
        if node.tag.split("}")[-1] == "maxRowsRetrieved":
            limit = int(node.get("value"))
    if limit is not None:
        result = result[:limit]

    columns = []
    for i in items:
        sample = next((r[i["name"]] for r in result if r[i["name"]] is not None), None)
        columns.append((i["name"], _xs_type(sample, i["datatype"])))
    return columns, [[r[n] for n in names] for r in result]


def _expand(ast, resolve):
    """Inline model calculations so aggregates inside them are visible."""
    if not isinstance(ast, tuple):
        return ast
    if ast[0] == "ref":
        target = resolve(ast[1])
        return _expand(target[1], resolve) if target[0] == "expr" else ast
    if ast[0] == "colref":
        return ast
    return tuple(_expand(c, resolve) if isinstance(c, tuple)
                 else [_expand(x, resolve) for x in c] if isinstance(c, list) else c for c in ast)


def _params_in(ast, out=None):
    out = [] if out is None else out
    if isinstance(ast, tuple):
        if ast[0] == "param":
            out.append(ast[1])
        for child in ast[1:]:
            if isinstance(child, tuple):
                _params_in(child, out)
            elif isinstance(child, list):
                for c in child:
                    _params_in(c, out)
    return out


def _xs_type(sample, datatype):
    datatype = (datatype or "").upper()
    if isinstance(sample, bool):
        return "xs:boolean"
    if isinstance(sample, int):
        return "xs:int"
    if isinstance(sample, float):
        return "xs:decimal" if datatype.startswith("DECIMAL") else "xs:double"
    if datatype == "DATE" or (isinstance(sample, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", sample)):
        return "xs:date"
    return "xs:string"


def render_xml(columns, rows) -> bytes:
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<dataset xmlns="http://developer.cognos.com/schemas/xmldata/1/" '
           'xmlns:xs="http://www.w3.org/2001/XMLSchema-instance">', "<metadata>"]
    for name, xs in columns:
        out.append(f'<item name="{xml_escape(name, {chr(34): "&quot;"})}" type="{xs}"/>')
    out.append("</metadata><data>")
    for row in rows:
        out.append("<row>" + "".join(
            '<value xs:nil="true"/>' if v is None else f"<value>{xml_escape(_text(v))}</value>" for v in row) + "</row>")
    out.append("</data></dataset>")
    return "".join(out).encode("utf-8")


def render_csv(columns, rows) -> bytes:
    lines = ["\t".join(name for name, _ in columns)]
    for row in rows:
        lines.append("\t".join("" if v is None else _text(v) for v in row))
    return b"\xff\xfe" + ("\r\n".join(lines) + "\r\n").encode("utf-16-le")


def _dataset_name(title):
    """A column title as the DataSet format spells it in an element name."""
    name = "".join("__" if ch == " " else ch if (ch.isalnum() or ch in "_.") else f"_x{ord(ch):04x}_"
                   for ch in str(title))
    return "e" + name if name[:1].isdigit() else name


def render_dataset(columns, rows) -> bytes:
    """The Mashup Service DataSet format: untyped, one element per cell."""
    names = [_dataset_name(name) for name, _ in columns]
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<dataSet xmlns="http://www.ibm.com/xmlns/prod/cognos/DataSet/201006"><dataTable><id>List1</id>']
    for row in rows:
        out.append("<row>" + "".join(
            f"<{n}/>" if v is None else f"<{n}>{xml_escape(_text(v))}</{n}>"
            for n, v in zip(names, row, strict=True)) + "</row>")
    out.append("</dataTable></dataSet>")
    return "".join(out).encode("utf-8")


def _prompt_answers(options):
    """Prompt values of a Mashup Service request: a promptAnswers document in
    xmlData, and the p_<name>=<value> shorthand."""
    values = {}
    for name, body in re.findall(r"<promptValues>\s*<name>([^<]*)</name>(.*?)</promptValues>",
                                 options.get("xmlData") or "", re.S):
        values[html_unescape(name)] = [html_unescape(v) for v in re.findall(r"<useValue>([^<]*)</useValue>", body)]
    for key, value in options.items():
        if key.startswith("p_"):
            values.setdefault(key[2:], []).append(value)
    return values


def _text(value):
    if isinstance(value, float):
        return repr(round(value, 6))
    return str(value)


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _parameter_values(body):
    values = {}
    for param in (body or {}).get("parameters") or []:
        collected = []
        for value in param.get("value") or []:
            if "use" in value:
                collected.append(value["use"])
            for edge in ("start", "end"):
                if isinstance(value.get(edge), dict) and "use" in value[edge]:
                    collected.append(value[edge]["use"])
        values[param.get("name")] = collected
    return values


def _output_format(body):
    for option in (body or {}).get("options") or []:
        if option.get("name") == "outputFormat":
            value = option.get("value")
            return (value[0] if isinstance(value, list) and value else value or "HTML").upper()
    return "HTML"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CognosMock/1.0"

    def log_message(self, *args):
        pass

    # -- plumbing -----------------------------------------------------------
    def _cookies(self):
        cookies = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                cookies[key] = value
        return cookies

    def _send(self, status, body=None, content_type="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        body = body or b""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or []):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message, code="error"):
        self._send(status, {"errorCode": code, "error": message, "messages": [message]})

    def _session(self):
        key = (self.headers.get("IBM-BA-Authorization") or "").strip()
        token = key[4:] if key.startswith("CAM ") else self._cookies().get("cam_passport")
        return token, SESSIONS.get(token or "")

    def _raw(self):
        """The request body, read once: a body left unread would be taken
        for the next request on a kept-alive connection."""
        if self._raw_body is None:
            length = int(self.headers.get("Content-Length") or 0)
            self._raw_body = self.rfile.read(length) if length else b""
        return self._raw_body

    def _body(self):
        raw = self._raw()
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def _open_session(self, user, created=True):
        token = secrets.token_hex(16)
        xsrf = self._cookies().get("XSRF-TOKEN") or secrets.token_hex(12)
        SESSIONS[token] = {"user": user, "xsrf": xsrf}
        self._send(201 if created else 200,
                   {"session_key": f"CAM {token}", "anonymous": False, "generation": 1, "shareable": False,
                    "canCallLogon": True, "cafContextId": f"CAFW{token[:8]}", "logEnabled": False},
                   headers=[("Set-Cookie", f"cam_passport={token}; Path=/; HttpOnly"),
                            ("Set-Cookie", f"XSRF-TOKEN={xsrf}; Path=/")])

    # -- routing ------------------------------------------------------------
    def _route(self):
        self._raw_body = None
        self._raw()
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        REQUEST_LOG.append((self.command, path, dict(query)))
        if path.startswith(RDS + "/"):
            with _LOCK:
                try:
                    return self._mashup(path[len(RDS):].rstrip("/"), query)
                except QueryError as exc:
                    return self._rds_error(500, str(exc))
        if not path.startswith(API):
            return self._error(404, "Not found.")
        rest = path[len(API):].rstrip("/")
        with _LOCK:
            try:
                self._dispatch(rest, query)
            except QueryError as exc:
                self._error(500, str(exc), "report_execution_failed")

    do_GET = do_PUT = do_POST = do_DELETE = _route

    def _dispatch(self, rest, query):
        method = self.command
        if rest == "/session":
            return self._session_route(method)
        token, session = self._session()
        if session is None:
            return self._error(401, "Authentication required.", "authentication_required")
        if method != "GET" and ENFORCE_XSRF:
            sent = self.headers.get("X-XSRF-Token")
            if not sent or sent != session["xsrf"]:
                return self._error(403, "XSRF token validation failed.", "xsrf_failed")
        user = session["user"]
        fields = [f.strip() for f in (query.get("fields") or "").split(",") if f.strip()]

        if rest == "/content" and method == "GET":
            roots = [OBJECTS[".public_folders"], OBJECTS[f".my_folders_{user}"]]
            return self._send(200, {"content": [_public(o, fields, user) for o in roots]})

        m = re.fullmatch(r"/content/([^/]+)(/items)?", rest)
        if m:
            oid = f".my_folders_{user}" if m.group(1) == ".my_folders" else m.group(1)
            obj = OBJECTS.get(oid)
            if obj is None or not can_read(user, oid):
                return self._error(404, "Object not found.", "not_found")
            if m.group(2) and method == "GET":
                children = [o for o in OBJECTS.values() if o["parent"] == oid and can_read(user, o["id"])]
                if query.get("nav_filter") == "true":
                    children = [o for o in children if not o.get("hidden")]
                return self._send(200, {"content": [_public(o, fields, user) for o in children]})
            if m.group(2) and method == "POST":
                body = self._body()
                if not body or not body.get("type"):
                    return self._error(400, "The 'type' property is required.")
                if not ALLOW_CONTENT_CREATE or not can_write(user, oid):
                    return self._error(403, "You do not have write permission on this location.", "forbidden")
                new_id = "i" + secrets.token_hex(16).upper()
                _add(new_id, body["type"], body.get("defaultName") or "New object", oid, owner=user,
                     readers={f"user:{user}"}, writers={f"user:{user}"},
                     **({"specification": body["specification"]} if body.get("specification") else {}))
                return self._send(201, _public(OBJECTS[new_id], fields, user))
            if not m.group(2) and method == "GET":
                return self._send(200, _public(obj, fields, user))
            if not m.group(2) and method == "DELETE":
                if not can_write(user, oid):
                    return self._error(403, "You do not have write permission on this object.", "forbidden")
                del OBJECTS[oid]
                return self._send(200, {})

        if rest == "/modules" and method == "GET":
            modules = [o for o in OBJECTS.values()
                       if o["type"] in ("module", "dataSet2", "uploadedFile") and can_read(user, o["id"])]
            return self._send(200, {"modules": [
                {"id": o["id"], "name": o["defaultName"], "label": o["module"].get("label"),
                 "defaultDescription": o.get("defaultDescription"), "lastModified": o["modificationTime"]}
                for o in modules]})

        m = re.fullmatch(r"/modules/([^/]+)(/metadata)?", rest)
        if m and method == "GET":
            obj = OBJECTS.get(m.group(1))
            if obj is None or "module" not in obj or not can_read(user, obj["id"]):
                return self._error(404, "Module not found.", "not_found")
            if obj["id"] in FAIL_METADATA_IDS:
                return self._error(503, "The metadata service is busy.", "unavailable")
            if obj["type"] == "package" and not PACKAGE_METADATA:
                return self._error(404, "The object is not a module.", "not_found")
            return self._send(200, copy.deepcopy(obj["module"]))

        if rest == "/datasources" and method == "GET":
            if "admins" not in USERS[user]["groups"]:
                return self._error(403, "The capability to manage data server connections is required.", "forbidden")
            return self._send(200, {"dataSources": DATASOURCES})

        m = re.fullmatch(r"/reports/([^/]+)/parameters", rest)
        if m and method == "GET":
            report = self._report(user, m.group(1))
            if report is None:
                return self._error(404, "Report not found.", "not_found")
            return self._send(200, copy.deepcopy(report[0].get("parameters") or []))

        m = re.fullmatch(r"/reports/([^/]+)/execute", rest)
        if m and method == "POST":
            if not SYNC_EXECUTE_AVAILABLE:
                return self._error(404, "Not found.")
            return self._execute(user, m.group(1), query)

        m = re.fullmatch(r"/executions/events/([^/]+)", rest)
        if m and method == "GET":
            run = EXECUTIONS.get(m.group(1))
            if run is None or run["user"] != user:
                return self._send(200, {"status": "unknown"})
            if run["status"] == "executing":
                run["polls_left"] -= 1
                if run["polls_left"] <= 0:
                    run["status"] = "failed" if run.get("error") else "succeeded"
            body = {"eventID": m.group(1), "status": run["status"]}
            if run["status"] == "succeeded":
                body["outputs"] = [{"id": run["output_id"], "format": run["format"]}]
            if run["status"] == "failed":
                body["error"] = run["error"]
            return self._send(200, body)

        m = re.fullmatch(r"/reports/outputs/([^/]+)/content", rest)
        if m and method == "GET":
            output = OUTPUTS.get(m.group(1))
            if output is None or output[2] != user:
                return self._error(404, "Output not found.", "not_found")
            return self._send(200, output[1], content_type=output[0])

        return self._error(404, "Not found.")

    # -- Mashup Service -----------------------------------------------------
    def _rds_error(self, status, message):
        self._send(status, ('<rds:error xmlns:rds="http://developer.cognos.com/schemas/rds/types/2">'
                            f"<rds:message>{xml_escape(message)}</rds:message></rds:error>").encode(),
                   content_type="text/xml; charset=utf-8")

    def _form(self):
        return {k: v[0] for k, v in parse_qs(self._raw().decode("utf-8", "replace")).items()}

    def _mashup(self, rest, query):
        method = self.command
        if not MASHUP_AVAILABLE:
            return self._error(404, "Not found.")
        form = self._form() if method == "POST" else {}
        options = {**query, **form}
        if rest == "/auth/logon":
            return self._mashup_logon(options.get("xmlData") or "")
        # The classic dispatcher knows the passport cookie, not the REST header.
        token = self._cookies().get("cam_passport")
        session = SESSIONS.get(token or "")
        if session is None or (MASHUP_OWN_LOGON and not session.get("rds")):
            return self._rds_error(403, "RDS-ERR-1020 The currently provided credentials are invalid. "
                                        "Please provide the logon credentials.")
        if method != "GET" and ENFORCE_XSRF and self.headers.get("X-XSRF-Token") != session["xsrf"]:
            return self._rds_error(403, "XSRF token validation failed.")
        user = session["user"]

        m = re.fullmatch(r"/sessionOutput/conversationID/([^/]+)", rest)
        if m and method == "GET":
            run = CONVERSATIONS.get(m.group(1))
            if run is None or run["user"] != user:
                return self._rds_error(404, "RDS-ERR-1021 The conversation is not known to the report data service.")
            if run["polls_left"] > 0:
                run["polls_left"] -= 1
                return self._mashup_working(m.group(1))
            del CONVERSATIONS[m.group(1)]
            if run.get("error"):
                return self._rds_error(500, run["error"])
            return self._send(200, run["output"][1], content_type=run["output"][0])

        m = (re.fullmatch(r"/outputFormat/report/([^/]+)/([^/]+)", rest)
             or re.fullmatch(r"/reportData/report/([^/]+)", rest))
        if not m:
            return self._rds_error(404, "RDS-ERR-1000 The resource type is not known to the report data service.")
        found = self._report(user, m.group(1))
        if found is None:
            return self._rds_error(404, f"RDS-ERR-1018 The report '{m.group(1)}' could not be found or run.")
        report, saved = found
        if rest.startswith("/outputFormat"):
            fmt = m.group(2)
            if fmt not in ("XML", "CSV") or not MASHUP_XML_OUTPUT:
                return self._rds_error(400, f"RDS-ERR-1016 The output format '{fmt}' is not available for "
                                            "this report.")
        else:
            fmt = options.get("fmt") or "layoutDataXML"
            if fmt != "DataSet":
                return self._rds_error(400, f"RDS-ERR-1016 The output format '{fmt}' is not served by this "
                                            "simulator.")
        params = {**saved, **_prompt_answers(options)}
        row_limit = int(options.get("rowLimit") or 0)

        def produce():
            columns, rows = run_specification(report["specification"], params, user)
            if fmt == "XML":
                return "text/xml; charset=utf-8", render_xml(columns, rows)
            if fmt == "CSV":
                return "text/csv; charset=utf-16le", render_csv(columns, rows)
            return "text/xml; charset=utf-8", render_dataset(columns, rows[:row_limit] if row_limit else rows)

        mode = (options.get("async") or "AUTO").upper()
        if mode == "OFF":
            content_type, payload = produce()
            return self._send(200, payload, content_type=content_type)
        conversation = "i" + secrets.token_hex(16).upper()
        run = {"user": user, "polls_left": 2 if report.get("simulated_seconds") else 1, "output": None,
               "error": None}
        try:
            run["output"] = produce()
        except QueryError as exc:
            run["error"] = str(exc)
        CONVERSATIONS[conversation] = run
        return self._mashup_working(conversation, redirect=mode == "AUTO" or MASHUP_ASYNC == "redirect")

    def _mashup_working(self, conversation, redirect=None):
        # The address a real server hands out is its internal dispatcher's.
        url = f"http://dispatcher.internal:9300/p2pd/servlet/dispatch/rds/sessionOutput/conversationID/{conversation}"
        if redirect or (redirect is None and MASHUP_ASYNC == "redirect"):
            return self._send(303, b"", headers=[("Location", url)])
        return self._send(202, ('<rds:receipt xmlns:rds="http://developer.cognos.com/schemas/rds/types/2">'
                                f"<rds:status>working</rds:status><rds:url>{url}</rds:url>"
                                f"<rds:conversationID>{conversation}</rds:conversationID></rds:receipt>").encode(),
                          content_type="text/xml; charset=utf-8")

    def _mashup_logon(self, xml_data):
        given = dict(re.findall(r"<name>([^<]*)</name>.*?<actualValue>([^<]*)</actualValue>", xml_data, re.S))
        user = None
        if given.get("CAMAPILoginKey"):
            user = API_KEYS.get(given["CAMAPILoginKey"])
        elif given.get("CAMNamespace") in NAMESPACES and PASSWORD_LOGIN_ENABLED:
            name = given.get("CAMUsername")
            if name in USERS and USERS[name]["password"] == given.get("CAMPassword"):
                user = name
        if user is None:
            return self._send(200, b'<auth:credentialPrompt xmlns:auth="http://developer.cognos.com/schemas/ccs/auth/'
                                   b'types/1"><auth:missingValue>CAMPassword</auth:missingValue>'
                                   b"</auth:credentialPrompt>", content_type="text/xml; charset=utf-8")
        token = secrets.token_hex(16)
        xsrf = self._cookies().get("XSRF-TOKEN") or secrets.token_hex(12)
        SESSIONS[token] = {"user": user, "xsrf": xsrf, "rds": True}
        return self._send(200, ('<auth:accountInfo xmlns:auth="http://developer.cognos.com/schemas/ccs/auth/types/1">'
                                f"<auth:accountID>{user}</auth:accountID><auth:displayName>{user}</auth:displayName>"
                                "</auth:accountInfo>").encode(), content_type="text/xml; charset=utf-8",
                          headers=[("Set-Cookie", f"cam_passport={token}; Path=/; HttpOnly"),
                                   ("Set-Cookie", f"XSRF-TOKEN={xsrf}; Path=/")])

    # -- session ------------------------------------------------------------
    def _session_route(self, method):
        token, session = self._session()
        if method == "GET":
            if session is not None:
                return self._send(200, {"session_key": f"CAM {token}", "anonymous": False, "generation": 1})
            auth = self.headers.get("Authorization") or ""
            if SSO_ENABLED and auth.startswith("Negotiate "):
                try:
                    principal = base64.b64decode(auth.split(" ", 1)[1]).decode()
                except Exception:
                    principal = ""
                user = principal.split("@")[0]
                if user in USERS:
                    return self._open_session(user, created=False)
            xsrf = self._cookies().get("XSRF-TOKEN") or secrets.token_hex(12)
            headers = [("Set-Cookie", f"XSRF-TOKEN={xsrf}; Path=/")]
            if SSO_ENABLED:
                headers.append(("WWW-Authenticate", "Negotiate"))
            return self._send(401, {"errorCode": "authentication_required", "error": "Authentication required.",
                                    "promptInfo": {"displayObjects": [{"name": "CAMNamespace", "promptOptions": [
                                        {"id": ns, "value": label} for ns, label in NAMESPACES.items()]}]}},
                              headers=headers)
        if method == "DELETE":
            if session is None:
                return self._error(401, "Authentication required.", "authentication_required")
            del SESSIONS[token]
            return self._send(204)
        if method == "PUT":
            body = self._body()
            if body is None or not isinstance(body.get("parameters"), list):
                return self._error(400, "Invalid request body.")
            params = {p.get("name"): p.get("value") for p in body["parameters"]}
            if params.get("CAMAPILoginKey"):
                user = API_KEYS.get(params["CAMAPILoginKey"])
                if user is None:
                    return self._error(401, "The API key is not valid or has been revoked.", "invalid_credentials")
                return self._open_session(user)
            namespace = params.get("CAMNamespace")
            if namespace and namespace not in NAMESPACES:
                return self._error(403, "Invalid namespace.", "invalid_namespace")
            if not namespace:
                return self._error(401, "Select a namespace.", "authentication_required")
            if not PASSWORD_LOGIN_ENABLED:
                return self._error(401, "This namespace does not accept a user name and password.",
                                   "invalid_credentials")
            user = params.get("CAMUsername")
            if user not in USERS or USERS[user]["password"] != params.get("CAMPassword"):
                return self._error(401, "The provided credentials are invalid.", "invalid_credentials")
            return self._open_session(user)
        return self._error(405, "Method not allowed.")

    # -- execution ----------------------------------------------------------
    def _report(self, user, report_id):
        """(report object, saved parameter values) for a report or report view."""
        obj = OBJECTS.get(report_id)
        if obj is None or not can_read(user, report_id):
            return None
        saved = {}
        if obj["type"] == "reportView":
            saved = dict(obj.get("saved_parameters") or {})
            obj = OBJECTS.get(obj.get("base"))
            if obj is None or not can_read(user, obj["id"]):
                return None
        if obj["type"] not in ("report", "query", "analysis", "interactiveReport"):
            return None
        return obj, saved

    def _execute(self, user, report_id, query):
        body = self._body()
        if body is None:
            return self._error(400, "Invalid request body.")
        found = self._report(user, report_id)
        if found is None:
            return self._error(404, "Report not found.", "not_found")
        report, saved = found
        fmt = _output_format(body)
        params = {**saved, **_parameter_values(body)}
        is_async = (query.get("async", "true").lower() != "false")
        seconds = report.get("simulated_seconds", 0)

        def produce():
            columns, rows = run_specification(report["specification"], params, user)
            if fmt == "XML":
                return "text/xml; charset=utf-8", render_xml(columns, rows)
            if fmt == "CSV":
                return "text/csv; charset=utf-16le", render_csv(columns, rows)
            raise QueryError(f"RSV-SRV-0063 The output format '{fmt}' is not served by this simulator.")

        if not is_async:
            timeout_ms = int(body.get("timeoutMs") or 30000)
            if seconds * 1000 > timeout_ms:
                return self._error(408, "The report did not finish within timeoutMs.", "timeout")
            content_type, payload = produce()
            if SYNC_ENVELOPE:
                return self._send(200, {"status": "complete", "outputFormat": fmt, "contentType": content_type,
                                        "output": base64.b64encode(payload).decode(), "encoding": "base64"})
            return self._send(200, payload, content_type=content_type)

        event_id = "e" + secrets.token_hex(8)
        run = {"user": user, "polls_left": 2 if seconds else 1, "status": "executing", "format": fmt,
               "output_id": None, "error": None}
        try:
            content_type, payload = produce()
            run["output_id"] = "o" + secrets.token_hex(8)
            OUTPUTS[run["output_id"]] = (content_type, payload, user)
        except QueryError as exc:
            run["error"] = str(exc)
        EXECUTIONS[event_id] = run
        return self._send(201, {"eventID": event_id})


def expire_sessions() -> None:
    """Drop every session, as an idle timeout or a server restart does."""
    with _LOCK:
        SESSIONS.clear()


def reset() -> None:
    """Back to the shipped state: content, switches, sessions and logs."""
    global PASSWORD_LOGIN_ENABLED, SSO_ENABLED, ENFORCE_XSRF, FLAT_FIELDS, SYNC_ENVELOPE
    global PACKAGE_METADATA, SPECIFICATION_READABLE, ALLOW_CONTENT_CREATE, SYNC_EXECUTE_AVAILABLE
    global MASHUP_AVAILABLE, MASHUP_XML_OUTPUT, MASHUP_ASYNC, MASHUP_OWN_LOGON
    MASHUP_AVAILABLE = MASHUP_XML_OUTPUT = True
    MASHUP_ASYNC, MASHUP_OWN_LOGON = "receipt", False
    PASSWORD_LOGIN_ENABLED = SSO_ENABLED = ENFORCE_XSRF = True
    FLAT_FIELDS = SYNC_ENVELOPE = PACKAGE_METADATA = False
    SPECIFICATION_READABLE = ALLOW_CONTENT_CREATE = SYNC_EXECUTE_AVAILABLE = True
    FAIL_METADATA_IDS.clear()
    reset_content()
    with _LOCK:
        SESSIONS.clear()
        EXECUTIONS.clear()
        CONVERSATIONS.clear()
        OUTPUTS.clear()
        REQUEST_LOG.clear()


def make_server(port: int = 0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


if __name__ == "__main__":
    port = int(os.environ.get("COGNOS_MOCK_PORT", "9300"))
    srv = make_server(port, os.environ.get("COGNOS_MOCK_HOST", "0.0.0.0"))
    if os.environ.get("COGNOS_MOCK_VERSION", "").startswith(("11.", "12.0")):
        # Those versions run reports through the Mashup Service only.
        SYNC_EXECUTE_AVAILABLE = False
    print(f"Cognos simulator on http://localhost:{port}{API}  (admin/admin123, namespace CognosEx)", flush=True)
    srv.serve_forever()
