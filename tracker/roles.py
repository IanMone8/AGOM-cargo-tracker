"""The four AGOM users map onto these roles.

- Admin            -> Django superuser (maintains the site, uses /admin), or group "Admin" (same app rights as Owner)
- Owner            -> group "Owner": can see and do everything in the app
- Japan sender     -> group "Japan Sender": boxes, Japan lists, CSV import
- Myanmar checker  -> group "Myanmar Checker": arrival, receive checks, extra items

CSV import is Owner/Admin only; customer requests are hidden from the Japan sender.
"""
from functools import wraps

from django.core.exceptions import PermissionDenied

ADMIN = "Admin"
OWNER = "Owner"
JAPAN = "Japan Sender"
MYANMAR = "Myanmar Checker"
ALL_GROUPS = [ADMIN, OWNER, JAPAN, MYANMAR]

# Display time zone when a user hasn't chosen one (UserProfile.time_zone): by group.
DEFAULT_TIME_ZONES = {JAPAN: "Asia/Tokyo", MYANMAR: "Asia/Yangon", OWNER: "Asia/Bangkok", ADMIN: "Asia/Bangkok"}
MANAGER_TIME_ZONE = "Asia/Bangkok"          # superusers


def _in_group(user, name):
    if not user.is_authenticated:
        return False
    cache = getattr(user, "_agom_groups", None)
    if cache is None:
        cache = set(user.groups.values_list("name", flat=True))
        user._agom_groups = cache
    return name in cache


def is_manager(user):
    return user.is_authenticated and (user.is_superuser or _in_group(user, OWNER) or _in_group(user, ADMIN))


def can_edit_japan(user):
    """Create boxes, edit Japan lists, import CSV."""
    return is_manager(user) or _in_group(user, JAPAN)


def can_check(user):
    """Record Myanmar arrival, receive checks and extra items."""
    return is_manager(user) or _in_group(user, MYANMAR)


MYANMAR_STATUSES = ("arrived", "checked")       # box statuses only the Myanmar side sets


def can_set_box_status(user, status):
    """Arrived / Checked come only from the Myanmar side: the Myanmar check itself, the Myanmar checker or
    Owner / Admin (corrections). The Japan sender may only set Packed / Shipped – on every endpoint."""
    return status not in MYANMAR_STATUSES or can_check(user)


def default_time_zone(user):
    """The display time zone for a user who hasn't picked one: Japan Sender -> Tokyo, Myanmar Checker -> Yangon,
    Owner / Admin -> Bangkok (checked in that order of precedence: managers first)."""
    if is_manager(user):
        return MANAGER_TIME_ZONE
    for group in (JAPAN, MYANMAR):
        if _in_group(user, group):
            return DEFAULT_TIME_ZONES[group]
    return None                                  # no role: the site's TIME_ZONE


def is_japan_sender(user):
    """The Japan sender themself (group "Japan Sender", never the username) – not Owner / Admin."""
    return _in_group(user, JAPAN) and not is_manager(user)


def is_myanmar_checker(user):
    """The Myanmar checker themself – not Owner / Admin, who can also check."""
    return _in_group(user, MYANMAR) and not is_manager(user)


def can_see_money(user):
    """ENTER / edit yen amounts (item prices, bag price, cargo fee): Owner / Admin and the Japan sender."""
    return is_manager(user) or (_in_group(user, JAPAN) and not _in_group(user, MYANMAR))


def can_see_yen(user):
    """SEE yen amounts on the box page (item prices, bag price, cargo fee, Bag + Items + Cargo fee = Total), read-only:
    Owner / Admin, the Japan sender and the Myanmar checker."""
    return can_see_money(user) or can_check(user)


def can_import_csv(user):
    """CSV import of Japan lists: Owner / Admin, and the Japan sender (into new boxes or boxes still Packed –
    csv_import refuses rows for a box that has shipped)."""
    return can_edit_japan(user)


def can_view_reports(user):
    """Monthly cargo report (Excel / PDF): Owner / Admin, the Japan sender and the Myanmar checker – everyone who may
    see yen. Yen only (no customers, no Kyat); the boxes are the ones the user can see (Myanmar: shipped onwards)."""
    return can_see_yen(user)


def can_use_requests(user):
    """Customer requests – Owner / Admin and the Myanmar checker (not the Japan sender)."""
    return is_manager(user) or can_check(user)


def sees_unshipped_boxes(user):
    """Packed (not yet shipped) boxes are hidden from the Myanmar checker."""
    return is_manager(user) or can_edit_japan(user)


def can_use_customers(user):
    """Customer list / details – same people as customer requests (not the Japan sender)."""
    return can_use_requests(user)


def can_use_payments(user):
    """Order prices (Ks), customer payments, balances and credit: Owner / Admin and the Myanmar checker –
    never the Japan sender."""
    return can_use_customers(user)


def can_edit_payments(user):
    """Delete / edit a recorded payment, and mark old orders as paid: Owner / Admin only."""
    return is_manager(user)


def is_japan_locked(user, box):
    """The Japan sender's lock: once a box is no longer Packed (Shipped, Arrived, Checked) it is read-only for them.
    Owner / Admin are never locked (they can also set the box back to Packed to unlock it)."""
    return can_edit_japan(user) and not is_manager(user) and box.status != box.Status.PACKED


def can_edit_box_items(user, box):
    """Edit the Japan side of a box: the box header, add / edit / delete / copy items, the golf bag, CSV import.

    The Japan sender only while the box is Packed; Owner and Admin always.
    """
    return is_manager(user) or (can_edit_japan(user) and box.status == box.Status.PACKED)


def can_edit_box(user, box):
    """Open the box Edit page (Myanmar checker edits the Myanmar side)."""
    return can_edit_box_items(user, box) or can_check(user)


def role_name(user):
    if user.is_superuser:
        return "Admin"
    for name in ALL_GROUPS:
        if _in_group(user, name):
            return name
    return "Viewer"


def require(check):
    """View decorator: 403 unless check(user) is true."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not check(request.user):
                raise PermissionDenied("Your role cannot do this.")
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
