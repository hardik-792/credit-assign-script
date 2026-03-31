from pymongo import MongoClient
from datetime import datetime
import csv
import os

# ======================
# MongoDB Connection
# ======================
# MONGO_URI = "mongodb://localhost:27017"
MONGO_URI = "mongodb+srv://doapps-17a5ea5d-ea73-4d0d-a921-caecca4a6e50:i7oE4C582DtO9F60@db-bind-ai-mongodb-nyc3-97497-f5996d20.mongo.ondigitalocean.com/admin?authSource=admin&tls=true"
DB_NAME = "mydb"

client = MongoClient(MONGO_URI)
db = client[DB_NAME]

users_col = db.users
appsumo_users_col = db.appsumo_user_license
team_credit_col = db.team_credit_records

# ======================
# Config
# ======================
PLAN_IDS = [
    "PLAN-20251112-3GT92K4M",
    "PLAN-20251112-7BX61N8P",
    "PLAN-20251112-9QD53L2R",
    "PLAN-20251121-X9F2B7QK",
    "PLAN-20251121-A7H4M2ZQ",
    "PLAN-20251121-K3P9R8BX",
]

# CSV file to track processed users
PROCESSED_FILE = "processed_users.csv"


def get_credit_by_tier(tier: int) -> int:
    tier_credits = {1: 0, 2: 0, 3: 50, 4: 100, 5: 250, 6: 400, 7: 750}
    return tier_credits.get(tier, 0)


def get_batch_id(year: int, month: int) -> str:
    """Generate batch ID for monthly run"""
    return f"{year}-{month:02d}"


def load_processed_users(batch_id: str) -> set:
    """Load already processed user IDs for this batch from CSV"""
    processed = set()
    
    if not os.path.exists(PROCESSED_FILE):
        return processed
    
    try:
        with open(PROCESSED_FILE, 'r', newline='', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get('batch_id') == batch_id and row.get('status') == 'success':
                    processed.add(row['user_id'])
    except Exception as e:
        print(f"Warning: Error reading CSV: {e}")
    
    return processed


def save_processed_user(
    user_id: str,
    batch_id: str,
    status: str,
    tier: int = None,
    credit_added: int = None,
    old_credit: int = None,
    new_credit: int = None,
    reason: str = None
):
    """Append processed user to CSV file"""
    
    file_exists = os.path.exists(PROCESSED_FILE)
    
    fieldnames = [
        'user_id', 'batch_id', 'status', 'tier', 
        'credit_added', 'old_credit', 'new_credit', 
        'reason', 'processed_at'
    ]
    
    with open(PROCESSED_FILE, 'a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        
        # Write header if new file
        if not file_exists:
            writer.writeheader()
        
        writer.writerow({
            'user_id': user_id,
            'batch_id': batch_id,
            'status': status,
            'tier': tier or '',
            'credit_added': credit_added or '',
            'old_credit': old_credit or '',
            'new_credit': new_credit or '',
            'reason': reason or '',
            'processed_at': datetime.utcnow().isoformat()
        })


def process_users(year: int, month: int):
    """Process users for monthly credit addition"""
    
    batch_id = get_batch_id(year, month)
    print(f"📅 Starting batch: {batch_id}")
    print(f"📁 Tracking file: {PROCESSED_FILE}")
    
    # Load already processed users
    processed_users = load_processed_users(batch_id)
    print(f"📊 Already processed users in this batch: {len(processed_users)}")
    
    users = users_col.find({
        "subscription.plan_id": {"$in": PLAN_IDS}
    })

    stats = {
        "total": 0,
        "skipped_already_processed": 0,
        "skipped_no_license": 0,
        "skipped_invalid_tier": 0,
        "skipped_no_team_credit": 0,
        "success": 0,
        "failed": 0
    }

    for user in users:
        stats["total"] += 1
        user_id = user["userId"]
        print(f"\nProcessing user: {user_id}")

        # ----------------------
        # Check if Already Processed
        # ----------------------
        if user_id in processed_users:
            print("  ⏭️  Already processed in this batch, skipping")
            stats["skipped_already_processed"] += 1
            continue

        # ----------------------
        # Check AppSumo License
        # ----------------------
        appsumo_license = user.get("appsumo_license")
        if not appsumo_license:
            print("  ❌ No appsumo_license found, skipping")
            save_processed_user(user_id, batch_id, "skipped", reason="no_appsumo_license")
            stats["skipped_no_license"] += 1
            continue

        license_key = appsumo_license.get("license_key")
        if not license_key:
            print("  ❌ No license_key found, skipping")
            save_processed_user(user_id, batch_id, "skipped", reason="no_license_key")
            stats["skipped_no_license"] += 1
            continue

        # ----------------------
        # Fetch AppSumo User
        # ----------------------
        appsumo_user = appsumo_users_col.find_one({"license_key": license_key})

        if not appsumo_user:
            print("  ❌ License key not found in appsumo_user_collection")
            save_processed_user(user_id, batch_id, "skipped", reason="license_not_found")
            stats["skipped_no_license"] += 1
            continue

        tier = appsumo_user.get("tier")
        if not isinstance(tier, int):
            print("  ❌ Invalid or missing tier")
            save_processed_user(user_id, batch_id, "skipped", reason="invalid_tier")
            stats["skipped_invalid_tier"] += 1
            continue

        credit_to_add = get_credit_by_tier(tier)
        if credit_to_add == 0:
            print(f"  ⏭️  Tier {tier} gets 0 credits, skipping")
            save_processed_user(user_id, batch_id, "skipped", tier=tier, reason="zero_credit_tier")
            stats["skipped_invalid_tier"] += 1
            continue

        # ----------------------
        # Update Team Credits
        # ----------------------
        team_credit = team_credit_col.find_one({"admin_user_id": user_id})

        if not team_credit:
            print("  ❌ No team_credit_records found, skipping")
            save_processed_user(user_id, batch_id, "skipped", tier=tier, reason="no_team_credit")
            stats["skipped_no_team_credit"] += 1
            continue

        old_credit = team_credit.get("total_credit", 0)
        new_credit = old_credit + credit_to_add

        try:
            # Update credits in MongoDB
            team_credit_col.update_one(
                {"_id": team_credit["_id"]},
                {"$set": {"total_credit": new_credit}}
            )
            
            # Save to CSV AFTER successful update
            save_processed_user(
                user_id=user_id,
                batch_id=batch_id,
                status="success",
                tier=tier,
                credit_added=credit_to_add,
                old_credit=old_credit,
                new_credit=new_credit
            )
            
            # Add to in-memory set to prevent reprocessing in same run
            processed_users.add(user_id)
            
            print(f"  ✅ Tier {tier}: +{credit_to_add} credits ({old_credit} → {new_credit})")
            stats["success"] += 1
            
        except Exception as e:
            print(f"  ❌ Failed to update: {e}")
            save_processed_user(user_id, batch_id, "failed", tier=tier, reason=str(e))
            stats["failed"] += 1

    return stats


def print_stats(stats: dict):
    """Print processing statistics"""
    print("\n" + "=" * 50)
    print("PROCESSING SUMMARY")
    print("=" * 50)
    print(f"Total users found:          {stats['total']}")
    print(f"Already processed:          {stats['skipped_already_processed']}")
    print(f"Skipped (no license):       {stats['skipped_no_license']}")
    print(f"Skipped (invalid tier):     {stats['skipped_invalid_tier']}")
    print(f"Skipped (no team credit):   {stats['skipped_no_team_credit']}")
    print(f"Successfully processed:     {stats['success']}")
    print(f"Failed:                     {stats['failed']}")
    print("=" * 50)


# ======================
# Run
# ======================
if __name__ == "__main__":
    # Get current year and month
    now = datetime.utcnow()
    year = now.year
    month = now.month
    
    # Or specify manually:
    # year = 2025
    # month = 1
    
    print(f"🚀 Running credit update for {year}-{month:02d}")
    stats = process_users(year, month)
    print_stats(stats)
    print("\n🎉 Credit update process completed.")
    print(f"📁 Check '{PROCESSED_FILE}' for detailed log.")