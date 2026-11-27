"""Idempotent demo data seed for the Ventus appliance support desk."""

import datetime as dt
import os
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.catalog.models import Order, Product, RefundRequest

DEMO_USERNAMES = ("staff", "rhea", "arjun", "priya", "dev")

CUSTOMER_SPECS = (
    ("rhea", "Rhea", "Kapoor"),
    ("arjun", "Arjun", "Mehta"),
    ("priya", "Priya", "Nair"),
    ("dev", "Dev", "Sharma"),
)

PRODUCT_SPECS = (
    (
        "VN-AC-10S",
        "1.0T Inverter Split AC",
        Product.Category.APPLIANCE,
        "32999.00",
        "5-star inverter split for rooms up to 120 sq ft.",
    ),
    (
        "VN-AC-15S",
        "1.5T Inverter Split AC",
        Product.Category.APPLIANCE,
        "38999.00",
        "5-star inverter split for rooms up to 180 sq ft.",
    ),
    (
        "VN-AC-20S",
        "2.0T Inverter Split AC",
        Product.Category.APPLIANCE,
        "48999.00",
        "5-star inverter split for larger living rooms.",
    ),
    (
        "VN-AC-15W",
        "1.5T Window AC",
        Product.Category.APPLIANCE,
        "27999.00",
        "Compact window-mounted cooling unit.",
    ),
    (
        "VN-AC-20C",
        "2.0T Cassette AC",
        Product.Category.APPLIANCE,
        "62999.00",
        "Ceiling cassette unit for open-plan spaces.",
    ),
    (
        "VN-STAB-01",
        "Voltage Stabilizer",
        Product.Category.ACCESSORY,
        "3499.00",
        "Automatic stabilizer for inverter air conditioners.",
    ),
    (
        "VN-REM-UNI",
        "Universal Remote",
        Product.Category.ACCESSORY,
        "1299.00",
        "Programmable remote for all Ventus AC models.",
    ),
    (
        "VN-INST-STD",
        "Standard Installation",
        Product.Category.INSTALLATION,
        "1999.00",
        "Standard wall-mount installation and basic testing.",
    ),
)

ORDER_SPECS = (
    {
        "reference": "VN-1001",
        "customer": "rhea",
        "sku": "VN-AC-15S",
        "quantity": 1,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 8, 3, 10, 30),
        "delivered_days_ago": 45,
        "carrier": "Bluedart",
        "tracking_number": "TRK-1001",
        "shipping_address": "42, 2nd Cross, Indiranagar, Bengaluru, Karnataka 560038",
    },
    {
        "reference": "VN-1002",
        "customer": "arjun",
        "sku": "VN-STAB-01",
        "quantity": 2,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 8, 20, 14, 15),
        "delivered_days_ago": 20,
        "carrier": "Delhivery",
        "tracking_number": "TRK-1002",
        "shipping_address": "7B, Bandra West, Mumbai, Maharashtra 400050",
    },
    {
        "reference": "VN-1003",
        "customer": "priya",
        "sku": "VN-AC-20S",
        "quantity": 1,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 9, 5, 9, 0),
        "delivered_days_ago": 10,
        "carrier": "Bluedart",
        "tracking_number": "TRK-1003",
        "shipping_address": "18, Adyar Main Road, Chennai, Tamil Nadu 600020",
    },
    {
        "reference": "VN-1004",
        "customer": "dev",
        "sku": "VN-INST-STD",
        "quantity": 1,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 9, 18, 16, 45),
        "delivered_days_ago": 15,
        "carrier": "",
        "tracking_number": "",
        "shipping_address": "31, Kothrud, Pune, Maharashtra 411038",
    },
    {
        "reference": "VN-1005",
        "customer": "rhea",
        "sku": "VN-REM-UNI",
        "quantity": 1,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 10, 1, 11, 20),
        "delivered_days_ago": 3,
        "carrier": "Delhivery",
        "tracking_number": "TRK-1005",
        "shipping_address": "42, 2nd Cross, Indiranagar, Bengaluru, Karnataka 560038",
    },
    {
        "reference": "VN-1006",
        "customer": "arjun",
        "sku": "VN-AC-10S",
        "quantity": 1,
        "status": "dispatched",
        "placed_at": dt.datetime(2026, 10, 12, 8, 5),
        "carrier": "Bluedart",
        "tracking_number": "TRK-1006",
        "shipping_address": "7B, Bandra West, Mumbai, Maharashtra 400050",
    },
    {
        "reference": "VN-1007",
        "customer": "priya",
        "sku": "VN-AC-15W",
        "quantity": 1,
        "status": "pending",
        "placed_at": dt.datetime(2026, 10, 25, 13, 40),
        "carrier": "",
        "tracking_number": "",
        "shipping_address": "18, Adyar Main Road, Chennai, Tamil Nadu 600020",
    },
    {
        "reference": "VN-1008",
        "customer": "dev",
        "sku": "VN-AC-20C",
        "quantity": 1,
        "status": "cancelled",
        "placed_at": dt.datetime(2026, 11, 2, 17, 10),
        "carrier": "",
        "tracking_number": "",
        "shipping_address": "31, Kothrud, Pune, Maharashtra 411038",
    },
    {
        "reference": "VN-1009",
        "customer": "rhea",
        "sku": "VN-AC-15S",
        "quantity": 2,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 11, 5, 10, 0),
        "delivered_days_ago": 12,
        "carrier": "Bluedart",
        "tracking_number": "TRK-1009",
        "shipping_address": "42, 2nd Cross, Indiranagar, Bengaluru, Karnataka 560038",
    },
    {
        "reference": "VN-1010",
        "customer": "arjun",
        "sku": "VN-STAB-01",
        "quantity": 1,
        "status": "dispatched",
        "placed_at": dt.datetime(2026, 11, 10, 12, 25),
        "carrier": "Delhivery",
        "tracking_number": "TRK-1010",
        "shipping_address": "7B, Bandra West, Mumbai, Maharashtra 400050",
    },
    {
        "reference": "VN-1011",
        "customer": "priya",
        "sku": "VN-REM-UNI",
        "quantity": 2,
        "status": "delivered",
        "placed_at": dt.datetime(2026, 11, 12, 15, 55),
        "delivered_days_ago": 8,
        "carrier": "Delhivery",
        "tracking_number": "TRK-1011",
        "shipping_address": "18, Adyar Main Road, Chennai, Tamil Nadu 600020",
    },
    {
        "reference": "VN-1012",
        "customer": "dev",
        "sku": "VN-INST-STD",
        "quantity": 1,
        "status": "pending",
        "placed_at": dt.datetime(2026, 11, 15, 9, 45),
        "carrier": "",
        "tracking_number": "",
        "shipping_address": "31, Kothrud, Pune, Maharashtra 411038",
    },
)

REFUND_SPECS = (
    {
        "reference": "VN-1001",
        "reason": "Compressor failed shortly after installation",
        "status": RefundRequest.Status.APPROVED,
        "source": RefundRequest.Source.CUSTOMER,
        "requested_days_ago": 40,
        "decided_days_ago": 38,
        "note": "Inspection confirmed a factory defect; replacement approved.",
    },
    {
        "reference": "VN-1002",
        "reason": "Stabilizer stopped regulating voltage",
        "status": RefundRequest.Status.DENIED,
        "source": RefundRequest.Source.AGENT,
        "requested_days_ago": 18,
        "decided_days_ago": 16,
        "note": "Outside the 7-day accessory return window.",
    },
    {
        "reference": "VN-1004",
        "reason": "Installation charge appears to be duplicated",
        "status": RefundRequest.Status.DENIED,
        "source": RefundRequest.Source.CUSTOMER,
        "requested_days_ago": 12,
        "decided_days_ago": 10,
        "note": "Installation services are non-refundable.",
    },
    {
        "reference": "VN-1006",
        "reason": "Changed mind before the order was delivered",
        "status": RefundRequest.Status.DENIED,
        "source": RefundRequest.Source.CUSTOMER,
        "requested_days_ago": 10,
        "decided_days_ago": 8,
        "note": "Order has not been delivered yet.",
    },
    {
        "reference": "VN-1009",
        "reason": "Wrong capacity was delivered by mistake",
        "status": RefundRequest.Status.APPROVED,
        "source": RefundRequest.Source.AGENT,
        "requested_days_ago": 7,
        "decided_days_ago": 5,
        "note": "Pickup and replacement with the ordered model approved.",
    },
    {
        "reference": "VN-1011",
        "reason": "Universal remote will not pair with the AC",
        "status": RefundRequest.Status.DENIED,
        "source": RefundRequest.Source.CUSTOMER,
        "requested_days_ago": 5,
        "decided_days_ago": 3,
        "note": "Outside the 7-day accessory return window.",
    },
    {
        "reference": "VN-1003",
        "reason": "Cooling is inadequate after two service visits",
        "status": RefundRequest.Status.PENDING,
        "source": RefundRequest.Source.CUSTOMER,
        "requested_days_ago": 2,
    },
)


def _days_ago(days: int):
    """Return a timezone-aware datetime ``days`` before now."""
    naive = (timezone.now() - dt.timedelta(days=days)).replace(tzinfo=None)
    return timezone.make_aware(naive)


class Command(BaseCommand):
    help = "Seed the appliance support demo data (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete demo data before seeding.")
        parser.add_argument("--password", default=None, help="Password for the demo customers.")
        parser.add_argument(
            "--staff-password", default=None, help="Password for the demo staff user."
        )

    def handle(self, *args, **options):
        user_model = get_user_model()
        env_password = os.environ.get("DEMO_PASSWORD")
        env_staff_password = os.environ.get("DEMO_STAFF_PASSWORD")
        password = options["password"] or env_password or "ventus-demo"
        staff_password = options["staff_password"] or env_staff_password or "ventus-staff"
        show_password = options["password"] is None and not env_password
        show_staff_password = options["staff_password"] is None and not env_staff_password

        if options["reset"]:
            user_model.objects.filter(username__in=DEMO_USERNAMES).delete()
            Product.objects.filter(sku__in=[spec[0] for spec in PRODUCT_SPECS]).delete()
            self.stdout.write("Demo data reset.")

        created = {"users": 0, "products": 0, "orders": 0, "refunds": 0}
        existing = {"users": 0, "products": 0, "orders": 0, "refunds": 0}

        users = {}
        for username, first_name, last_name in (
            ("staff", "Avery", "Stone"),
            *CUSTOMER_SPECS,
        ):
            is_staff = username == "staff"
            user, was_created = user_model.objects.get_or_create(
                username=username,
                defaults={
                    "first_name": first_name,
                    "last_name": last_name,
                    "is_staff": is_staff,
                    "is_active": True,
                    "is_superuser": False,
                },
            )
            users[username] = user
            user.first_name = first_name
            user.last_name = last_name
            user.is_staff = is_staff
            user.is_active = True
            user.is_superuser = False
            user.set_password(staff_password if is_staff else password)
            user.save()
            self._record(created, existing, "users", was_created)

        products = {}
        for sku, name, category, price, description in PRODUCT_SPECS:
            product, was_created = Product.objects.get_or_create(
                sku=sku,
                defaults={
                    "name": name,
                    "category": category,
                    "price": Decimal(price),
                    "description": description,
                    "in_stock": True,
                },
            )
            products[sku] = product
            self._record(created, existing, "products", was_created)

        orders = {}
        for spec in ORDER_SPECS:
            order, was_created = self._get_or_create_order(spec, users, products)
            orders[spec["reference"]] = order
            self._record(created, existing, "orders", was_created)

        for spec in REFUND_SPECS:
            order = orders[spec["reference"]]
            requested_at = _days_ago(spec["requested_days_ago"])
            if requested_at < order.placed_at:
                raise CommandError(
                    f"Refund for {order.reference} was requested before the order was placed."
                )
            if order.delivered_at is not None and requested_at < order.delivered_at:
                raise CommandError(
                    f"Refund for {order.reference} was requested before the order was delivered."
                )

            defaults = {
                "status": spec["status"],
                "source": spec["source"],
                "requested_at": requested_at,
            }
            if spec["status"] != RefundRequest.Status.PENDING:
                decided_at = _days_ago(spec["decided_days_ago"])
                if decided_at < requested_at:
                    raise CommandError(
                        f"Refund for {order.reference} was decided before it was requested."
                    )
                defaults.update(
                    {
                        "decided_at": decided_at,
                        "decided_by": users["staff"],
                        "decision_note": spec["note"],
                    }
                )
            _, was_created = RefundRequest.objects.get_or_create(
                order=order,
                reason=spec["reason"],
                defaults=defaults,
            )
            self._record(created, existing, "refunds", was_created)

        self.stdout.write(self.style.SUCCESS("Ventus demo seed complete."))
        for key in ("users", "products", "orders", "refunds"):
            self.stdout.write(f"{key.title()}: {created[key]} created, {existing[key]} existing")
        if show_password:
            self.stdout.write(
                f"Customer logins (rhea/arjun/priya/dev): {password} "
                "(demo only — do not use in production)"
            )
        if show_staff_password:
            self.stdout.write(
                f"Staff login (staff): {staff_password} (demo only — do not use in production)"
            )

    @staticmethod
    def _record(created, existing, key, was_created):
        bucket = created if was_created else existing
        bucket[key] += 1

    @staticmethod
    def _get_or_create_order(spec, users, products):
        product = products[spec["sku"]]
        defaults = {
            "customer": users[spec["customer"]],
            "product": product,
            "quantity": spec["quantity"],
            "unit_price": product.price,
            "status": spec["status"],
            "carrier": spec["carrier"],
            "tracking_number": spec["tracking_number"],
            "shipping_address": spec["shipping_address"],
            "placed_at": timezone.make_aware(spec["placed_at"]),
            "delivered_at": (
                _days_ago(spec["delivered_days_ago"]) if "delivered_days_ago" in spec else None
            ),
        }
        return Order.objects.get_or_create(reference=spec["reference"], defaults=defaults)
