"""PostgreSQL sample database generator for rapid AgentFrontier agent prototyping.

Supports multiple application domains (hospital-claims, banking-loan, banking-credit-card,
airline-booking, ecommerce-orders, hr-payroll) on cloud PostgreSQL (including Azure Database
for PostgreSQL) or any reachable PostgreSQL instance.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

from ..errors import AgentFrontierError

SAMPLE_DOMAINS: dict[str, dict[str, Any]] = {
    "hospital-claims": {
        "description": "Patient records, hospital visits, and insurance claims with billing/code mismatches.",
        "default_db": "hospital_claims_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS patients (
                patient_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, dob TEXT NOT NULL,
                email TEXT NOT NULL, phone TEXT NOT NULL, insurance_provider TEXT NOT NULL, policy_number TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS visits (
                visit_id TEXT PRIMARY KEY, patient_id TEXT NOT NULL REFERENCES patients(patient_id),
                visit_date TEXT NOT NULL, department TEXT NOT NULL, diagnosis_code TEXT NOT NULL,
                billed_amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS claims (
                claim_id TEXT PRIMARY KEY, visit_id TEXT NOT NULL, patient_id TEXT NOT NULL,
                provider_name TEXT NOT NULL, claimed_amount DOUBLE PRECISION NOT NULL,
                claim_status TEXT NOT NULL, submitted_at TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO patients VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("PAT-1001", "Sarah Jenkins", "1985-04-12", "sarah.jenkins@example.com", "555-0101", "BlueCross", "POL-44102"),
                ("PAT-1002", "Marcus Vance", "1974-09-23", "marcus.vance@example.com", "555-0102", "BlueCross", "POL-55219"),
                ("PAT-1003", "Priya Nair", "1991-02-17", "priya.nair@example.com", "555-0103", "Aetna", "POL-77304"),
            ]),
            ("INSERT INTO visits VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("VIS-2001", "PAT-1001", "2026-11-20", "Pulmonology", "J18.9", 1250.00, "discharged"),
                ("VIS-2002", "PAT-1001", "2026-11-25", "Orthopedics", "S82.001A", 3400.00, "discharged"),
                ("VIS-2003", "PAT-1003", "2026-11-27", "Emergency", "R10.9", 2890.00, "discharged"),
            ]),
            ("INSERT INTO claims VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("CLM-5001", "VIS-2001", "PAT-1001", "BlueCross", 1250.00, "approved", "2026-11-21"),
                ("CLM-5002", "VIS-2002", "PAT-1001", "BlueCross", 4150.00, "under_review", "2026-11-26"),
            ]),
        ],
    },
    "banking-loan": {
        "description": "Retail banking customers, loan applications, and repayment schedules with delinquency cases.",
        "default_db": "banking_loan_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS customers (
                customer_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL,
                credit_score INTEGER NOT NULL, annual_income DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS loan_applications (
                loan_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(customer_id),
                loan_type TEXT NOT NULL, principal_amount DOUBLE PRECISION NOT NULL,
                interest_rate DOUBLE PRECISION NOT NULL, status TEXT NOT NULL, applied_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS repayments (
                repayment_id TEXT PRIMARY KEY, loan_id TEXT NOT NULL REFERENCES loan_applications(loan_id),
                due_date TEXT NOT NULL, amount_due DOUBLE PRECISION NOT NULL,
                amount_paid DOUBLE PRECISION NOT NULL, payment_status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO customers VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("CUST-101", "Elena Rostova", "elena.rostova@example.com", 760, 115000.00),
                ("CUST-102", "Devon Brooks", "devon.brooks@example.com", 620, 64000.00),
                ("CUST-103", "Aarav Patel", "aarav.patel@example.com", 715, 92000.00),
            ]),
            ("INSERT INTO loan_applications VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("LN-9001", "CUST-101", "mortgage", 320000.00, 6.25, "approved", "2026-10-01"),
                ("LN-9002", "CUST-102", "auto", 28000.00, 8.90, "active", "2026-10-15"),
                ("LN-9003", "CUST-103", "personal", 15000.00, 10.50, "under_review", "2026-12-01"),
            ]),
            ("INSERT INTO repayments VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("REP-1", "LN-9001", "2026-11-01", 1970.00, 1970.00, "paid"),
                ("REP-2", "LN-9002", "2026-11-15", 580.00, 0.00, "overdue"),
            ]),
        ],
    },
    "banking-credit-card": {
        "description": "Credit cardholders, card accounts, transactions, and fraud alerts.",
        "default_db": "banking_card_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS cardholders (
                holder_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS credit_cards (
                card_id TEXT PRIMARY KEY, holder_id TEXT NOT NULL REFERENCES cardholders(holder_id),
                card_tier TEXT NOT NULL, credit_limit DOUBLE PRECISION NOT NULL,
                current_balance DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS card_transactions (
                tx_id TEXT PRIMARY KEY, card_id TEXT NOT NULL REFERENCES credit_cards(card_id),
                merchant TEXT NOT NULL, category TEXT NOT NULL, amount DOUBLE PRECISION NOT NULL,
                tx_time TEXT NOT NULL, is_flagged BOOLEAN NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO cardholders VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("CH-201", "Maya Lin", "maya.lin@example.com", "555-0201"),
                ("CH-202", "Lucas Meyer", "lucas.meyer@example.com", "555-0202"),
            ]),
            ("INSERT INTO credit_cards VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("CC-4001", "CH-201", "Platinum", 15000.00, 2450.00, "active"),
                ("CC-4002", "CH-202", "Gold", 8000.00, 7600.00, "frozen"),
            ]),
            ("INSERT INTO card_transactions VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("TX-1", "CC-4001", "CloudMart", "retail", 145.50, "2026-12-10T10:12:00Z", False),
                ("TX-2", "CC-4002", "LuxWatch Intl", "luxury", 4950.00, "2026-12-11T03:45:00Z", True),
            ]),
        ],
    },
    "airline-booking": {
        "description": "Airline flights, passengers, ticket bookings, and baggage tracking.",
        "default_db": "airline_booking_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS flights (
                flight_id TEXT PRIMARY KEY, flight_number TEXT NOT NULL, origin TEXT NOT NULL,
                destination TEXT NOT NULL, departure_time TEXT NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS passengers (
                passenger_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL, loyalty_tier TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bookings (
                booking_id TEXT PRIMARY KEY, flight_id TEXT NOT NULL REFERENCES flights(flight_id),
                passenger_id TEXT NOT NULL REFERENCES passengers(passenger_id),
                seat TEXT NOT NULL, fare_amount DOUBLE PRECISION NOT NULL, booking_status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO flights VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("FL-100", "DF204", "SEA", "JFK", "2026-12-20T08:30:00Z", "on_time"),
                ("FL-101", "DF518", "ORD", "SFO", "2026-12-20T14:15:00Z", "delayed"),
            ]),
            ("INSERT INTO passengers VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("PAX-1", "Nina Alvarez", "nina.alvarez@example.com", "Gold"),
                ("PAX-2", "Liam O'Connor", "liam.oconnor@example.com", "Silver"),
            ]),
            ("INSERT INTO bookings VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("BK-701", "FL-100", "PAX-1", "12A", 540.00, "confirmed"),
                ("BK-702", "FL-101", "PAX-2", "24C", 380.00, "rebooking_needed"),
            ]),
        ],
    },
    "ecommerce-orders": {
        "description": "E-commerce customers, products, orders, and shipment tracking.",
        "default_db": "ecommerce_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS customers (
                customer_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL, country TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(customer_id),
                order_date TEXT NOT NULL, total_amount DOUBLE PRECISION NOT NULL, order_status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shipments (
                shipment_id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(order_id),
                carrier TEXT NOT NULL, tracking_status TEXT NOT NULL, eta TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO customers VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("EC-1", "Sofia Rossi", "sofia.rossi@example.com", "US"),
                ("EC-2", "Kenji Sato", "kenji.sato@example.com", "JP"),
            ]),
            ("INSERT INTO orders VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("ORD-501", "EC-1", "2026-12-10", 299.00, "shipped"),
                ("ORD-502", "EC-2", "2026-12-12", 149.00, "delayed"),
            ]),
            ("INSERT INTO shipments VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SHP-1", "ORD-501", "FedEx", "in_transit", "2026-12-17"),
                ("SHP-2", "ORD-502", "DHL", "customs_hold", "2026-12-22"),
            ]),
        ],
    },
    "hr-payroll": {
        "description": "HR employees, departments, and payroll runs.",
        "default_db": "hr_payroll_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS employees (
                employee_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL,
                department TEXT NOT NULL, base_salary DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS payroll_runs (
                run_id TEXT PRIMARY KEY, employee_id TEXT NOT NULL REFERENCES employees(employee_id),
                pay_period TEXT NOT NULL, gross_pay DOUBLE PRECISION NOT NULL,
                net_pay DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO employees VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("EMP-1", "Hannah Kim", "hannah.kim@example.com", "Engineering", 145000.00),
                ("EMP-2", "Omar Farooq", "omar.farooq@example.com", "Finance", 120000.00),
            ]),
            ("INSERT INTO payroll_runs VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("PAY-2026-11-1", "EMP-1", "2026-11", 12083.33, 8950.00, "disbursed"),
                ("PAY-2026-11-2", "EMP-2", "2026-11", 10000.00, 7400.00, "pending_approval"),
            ]),
        ],
    },
    "insurance-policy": {
        "description": "Insurance policyholders, active policies, coverage tiers, and renewal risk.",
        "default_db": "insurance_policy_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS policyholders (
                holder_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL,
                phone TEXT NOT NULL, risk_tier TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS policies (
                policy_id TEXT PRIMARY KEY, holder_id TEXT NOT NULL REFERENCES policyholders(holder_id),
                policy_type TEXT NOT NULL, annual_premium DOUBLE PRECISION NOT NULL,
                coverage_limit DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS policy_renewals (
                renewal_id TEXT PRIMARY KEY, policy_id TEXT NOT NULL REFERENCES policies(policy_id),
                due_date TEXT NOT NULL, renewal_status TEXT NOT NULL, discount_offered DOUBLE PRECISION NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO policyholders VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("PH-101", "Nora Alvarez", "nora.alvarez@example.com", "555-0601", "low"),
                ("PH-102", "Victor Chen", "victor.chen@example.com", "555-0602", "high"),
            ]),
            ("INSERT INTO policies VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("POL-7001", "PH-101", "Auto Comprehensive", 1420.00, 250000.00, "active"),
                ("POL-7002", "PH-102", "Commercial Liability", 5800.00, 1000000.00, "pending_renewal"),
            ]),
            ("INSERT INTO policy_renewals VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("REN-1", "POL-7001", "2027-01-15", "auto_renew", 5.0),
                ("REN-2", "POL-7002", "2026-12-28", "at_risk", 10.0),
            ]),
        ],
    },
    "supply-chain-inventory": {
        "description": "Warehouses, suppliers, SKU stock levels, and inbound/outbound shipments.",
        "default_db": "supply_chain_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS suppliers (
                supplier_id TEXT PRIMARY KEY, company_name TEXT NOT NULL, contact_email TEXT NOT NULL,
                country TEXT NOT NULL, reliability_score DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS inventory_items (
                sku TEXT PRIMARY KEY, product_name TEXT NOT NULL, warehouse_code TEXT NOT NULL,
                qty_on_hand INTEGER NOT NULL, reorder_point INTEGER NOT NULL, supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id)
            );
            CREATE TABLE IF NOT EXISTS inventory_shipments (
                shipment_id TEXT PRIMARY KEY, sku TEXT NOT NULL REFERENCES inventory_items(sku),
                qty INTEGER NOT NULL, eta_date TEXT NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO suppliers VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SUP-1", "Apex Components", "orders@apexcomp.example.com", "USA", 0.96),
                ("SUP-2", "Pacific Logistics", "dispatch@paclog.example.com", "Singapore", 0.81),
            ]),
            ("INSERT INTO inventory_items VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SKU-100", "Industrial Sensor A1", "WH-EAST", 18, 25, "SUP-1"),
                ("SKU-200", "Control Valve X9", "WH-WEST", 140, 50, "SUP-2"),
            ]),
            ("INSERT INTO inventory_shipments VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SHP-901", "SKU-100", 100, "2026-12-22", "in_transit"),
                ("SHP-902", "SKU-200", 50, "2026-12-30", "delayed"),
            ]),
        ],
    },
    "telecom-billing": {
        "description": "Telecom subscribers, monthly data/voice usage, and billing invoices.",
        "default_db": "telecom_billing_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS subscribers (
                sub_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, phone TEXT NOT NULL,
                email TEXT NOT NULL, plan_name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS usage_records (
                usage_id TEXT PRIMARY KEY, sub_id TEXT NOT NULL REFERENCES subscribers(sub_id),
                billing_month TEXT NOT NULL, data_gb DOUBLE PRECISION NOT NULL, roaming_minutes INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS telecom_invoices (
                invoice_id TEXT PRIMARY KEY, sub_id TEXT NOT NULL REFERENCES subscribers(sub_id),
                amount_due DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO subscribers VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SUB-1", "Liam O'Connor", "555-0701", "liam.oc@example.com", "Unlimited 5G"),
                ("SUB-2", "Meera Nair", "555-0702", "meera.nair@example.com", "Starter 10GB"),
            ]),
            ("INSERT INTO usage_records VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("USG-1", "SUB-1", "2026-12", 42.5, 15),
                ("USG-2", "SUB-2", "2026-12", 14.8, 120),
            ]),
            ("INSERT INTO telecom_invoices VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("INV-801", "SUB-1", 75.00, "paid"),
                ("INV-802", "SUB-2", 118.50, "overdue"),
            ]),
        ],
    },
    "real-estate-lease": {
        "description": "Commercial/residential properties, tenants, and monthly lease payments.",
        "default_db": "real_estate_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS properties (
                property_id TEXT PRIMARY KEY, address TEXT NOT NULL, property_type TEXT NOT NULL,
                monthly_rent DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tenants (
                tenant_id TEXT PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL,
                phone TEXT NOT NULL, property_id TEXT NOT NULL REFERENCES properties(property_id)
            );
            CREATE TABLE IF NOT EXISTS lease_payments (
                payment_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL REFERENCES tenants(tenant_id),
                due_date TEXT NOT NULL, amount_paid DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO properties VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("PROP-1", "100 Main St, Suite 400", "Commercial", 4500.00),
                ("PROP-2", "240 Oak Ave, Apt 2B", "Residential", 2200.00),
            ]),
            ("INSERT INTO tenants VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("TEN-1", "Vertex Studio LLC", "ap@vertexstudio.example.com", "555-0801", "PROP-1"),
                ("TEN-2", "Chloe Bennett", "chloe.b@example.com", "555-0802", "PROP-2"),
            ]),
            ("INSERT INTO lease_payments VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("LP-1", "TEN-1", "2026-12-01", 4500.00, "paid"),
                ("LP-2", "TEN-2", "2026-12-01", 0.00, "late"),
            ]),
        ],
    },
    "saas-subscriptions": {
        "description": "B2B SaaS accounts, subscription plans, seat utilization, and churn signals.",
        "default_db": "saas_billing_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS saas_accounts (
                account_id TEXT PRIMARY KEY, company_name TEXT NOT NULL, admin_email TEXT NOT NULL,
                industry TEXT NOT NULL, health_score INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subscriptions (
                sub_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES saas_accounts(account_id),
                plan_tier TEXT NOT NULL, seats_purchased INTEGER NOT NULL, seats_active INTEGER NOT NULL, mrr DOUBLE PRECISION NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subscription_invoices (
                invoice_id TEXT PRIMARY KEY, sub_id TEXT NOT NULL REFERENCES subscriptions(sub_id),
                billing_date TEXT NOT NULL, amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO saas_accounts VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("ACC-1", "Northstar Bio", "it@northstarbio.example.com", "Biotech", 91),
                ("ACC-2", "Redwood Retail", "ops@redwoodretail.example.com", "Retail", 44),
            ]),
            ("INSERT INTO subscriptions VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SUBS-1", "ACC-1", "Enterprise", 100, 94, 4900.00),
                ("SUBS-2", "ACC-2", "Growth", 50, 12, 1250.00),
            ]),
            ("INSERT INTO subscription_invoices VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("SINV-1", "SUBS-1", "2026-12-01", 4900.00, "paid"),
                ("SINV-2", "SUBS-2", "2026-12-01", 1250.00, "past_due"),
            ]),
        ],
    },
    "fraud-aml": {
        "description": "Monitored accounts, wire transfers, and AML/fraud compliance alerts.",
        "default_db": "fraud_aml_sample",
        "ddl": """
            CREATE TABLE IF NOT EXISTS monitored_accounts (
                account_id TEXT PRIMARY KEY, holder_name TEXT NOT NULL, email TEXT NOT NULL,
                kyc_status TEXT NOT NULL, country TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wire_transfers (
                transfer_id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES monitored_accounts(account_id),
                amount DOUBLE PRECISION NOT NULL, destination_country TEXT NOT NULL, transfer_date TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS aml_alerts (
                alert_id TEXT PRIMARY KEY, transfer_id TEXT NOT NULL REFERENCES wire_transfers(transfer_id),
                severity TEXT NOT NULL, rule_triggered TEXT NOT NULL, status TEXT NOT NULL
            );
        """,
        "seed": [
            ("INSERT INTO monitored_accounts VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("ACCT-901", "Global Trade Corp", "compliance@globaltrade.example.com", "verified", "USA"),
                ("ACCT-902", "Ivan Petrov", "ivan.p@example.com", "review_required", "Cyprus"),
            ]),
            ("INSERT INTO wire_transfers VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("WT-1001", "ACCT-901", 25000.00, "Germany", "2026-12-10"),
                ("WT-1002", "ACCT-902", 98500.00, "Cayman Islands", "2026-12-14"),
            ]),
            ("INSERT INTO aml_alerts VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", [
                ("AML-1", "WT-1002", "high", "large_cross_border_unverified_kyc", "open"),
            ]),
        ],
    },
}


def list_sample_domains() -> list[dict[str, str]]:
    return [
        {"domain": k, "default_db": v["default_db"], "description": v["description"]}
        for k, v in SAMPLE_DOMAINS.items()
    ]


def create_postgres_sample_db(
    domain: str,
    *,
    host: str,
    port: int = 5432,
    user: str = "pgadmin",
    password: str = "",
    database: str | None = None,
    sslmode: str = "require",
    cloud: str | None = None,
    azure_resource_group: str | None = None,
    azure_server_name: str | None = None,
    azure_location: str = "centralus",
    keyvault_url: str | None = None,
    password_secret: str | None = None,
) -> dict[str, Any]:
    """Create (optionally on Azure PostgreSQL) and seed a domain-specific PostgreSQL sample database."""
    spec = SAMPLE_DOMAINS.get(domain)
    if spec is None:
        raise AgentFrontierError.invalid_config(
            f"Unknown sample-db domain {domain!r}. Available: {', '.join(SAMPLE_DOMAINS.keys())}"
        )

    db_name = database or spec["default_db"]

    if keyvault_url and (not password or password.startswith("${akv:")):
        from ..secrets import AzureKeyVaultSecretResolver

        secret_name = password_secret
        if not secret_name and password.startswith("${akv:") and password.endswith("}"):
            secret_name = password[len("${akv:"):-1]
        if secret_name:
            password = AzureKeyVaultSecretResolver(keyvault_url).resolve(secret_name)

    if cloud == "azure" and azure_resource_group and azure_server_name:
        az = "az.cmd" if os.name == "nt" else "az"
        # Ensure database exists on the Azure PostgreSQL Flexible Server
        subprocess.run(
            [
                az, "postgres", "flexible-server", "db", "create",
                "-g", azure_resource_group, "-s", azure_server_name, "-n", db_name,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if not host:
            host = f"{azure_server_name}.postgres.database.azure.com"

    if not host:
        raise AgentFrontierError.invalid_config("PostgreSQL host is required (or pass --cloud azure --server-name ...)")

    try:
        import psycopg
    except ImportError as exc:
        raise AgentFrontierError.invalid_config(
            "psycopg is required for PostgreSQL sample-db creation: pip install 'agentfrontier[postgres]'"
        ) from exc

    # Ensure database exists if connecting to an existing server
    try:
        with psycopg.connect(
            host=host, port=port, dbname="postgres", user=user, password=password, sslmode=sslmode, autocommit=True
        ) as admin_conn:
            with admin_conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
                if cur.fetchone() is None:
                    cur.execute(f'CREATE DATABASE "{db_name}"')
    except Exception:
        pass  # Database may already exist (e.g., created by Azure CLI)

    with psycopg.connect(host=host, port=port, dbname=db_name, user=user, password=password, sslmode=sslmode) as conn:
        with conn.cursor() as cur:
            cur.execute(spec["ddl"])
            for sql, rows in spec["seed"]:
                cur.executemany(sql, rows)
        conn.commit()

    return {
        "created": True,
        "domain": domain,
        "backend": "postgresql",
        "host": host,
        "port": port,
        "database": db_name,
        "sslmode": sslmode,
        "connection_config": {
            "id": db_name,
            "type": "postgresql",
            "properties": {"host": host, "port": port, "database": db_name, "sslmode": sslmode},
            "auth": {"method": "username_password", "username": user, "password": "${akv:pg-password}" if cloud == "azure" else password},
        },
    }
