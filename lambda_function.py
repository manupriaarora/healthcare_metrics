
import json
import boto3
import io
from datetime import datetime
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
import os # It's a good practice to use os for environment variables

# Best practice is to use environment variables for hardcoded values like these.
# This makes your code more portable and secure.
# BUCKET_NAME = os.environ.get("S3_BUCKET_NAME")
# FOLDER_ID = os.environ.get("GOOGLE_DRIVE_FOLDER_ID")

# Hardcoded values for demonstration
BUCKET_NAME = "healthcare-de-project"
FOLDER_ID = "1p6-TJjXciwDZMHviVTTrvcd4KF1W8gs4"

# Use a single boto3 client instance
s3 = boto3.client("s3")
secrets_manager = boto3.client("secretsmanager")

def lambda_handler(event, context):
    print("Lambda function execution started.")
    """
    Downloads files from a specific Google Drive folder and uploads them to an S3 bucket.
    This function has been refactored for better error handling, and to highlight areas
    for improvement, such as pagination and secret management.
    """
    try:
        # Fetch Google Drive credentials from AWS Secrets Manager
        secret = secrets_manager.get_secret_value(SecretId="google/drive/service-account")
        creds_json = json.loads(secret["SecretString"])
        
        # Build Google Drive service object
        creds = service_account.Credentials.from_service_account_info(
            creds_json,
            scopes=["https://www.googleapis.com/auth/drive.readonly"]
        )
        service = build("drive", "v3", credentials=creds)

    except Exception as e:
        # It's critical to handle potential errors in credential retrieval
        # or API service building.
        print(f"Error fetching secrets or building Google Drive service: {e}")
        return {
            'statusCode': 500,
            'body': json.dumps('Failed to initialize API service.')
        }

    # The Google Drive list API only returns the first 100 results by default.
    # You need to handle pagination to get all files in the folder.
    page_token = None
    file_count = 0
    try:
       while True:
            query = f"'{FOLDER_ID}' in parents"
            results = service.files().list(
                q=query,
                fields="nextPageToken, files(id, name, mimeType, modifiedTime)",
                pageToken=page_token
            ).execute()
            files = results.get('files', [])

            for file in files:
                file_id = file['id']
                file_name = file['name']
                modified_time = file['modifiedTime']
                s3_key = f"healthcare/raw/{file_name}"
                s3_metadata = {
                    'file_id': file_id,
                    'modified_time': modified_time
                }

                # Check if file exists in S3 and if the metadata matches
                try:
                    head = s3.head_object(Bucket=BUCKET_NAME, Key=s3_key)
                    metadata = head.get('Metadata', {})
                    # The metadata values from S3 are always strings
                    if metadata.get('file_id') == s3_metadata['file_id'] and metadata.get('modified_time') == s3_metadata['modified_time']:
                        print(f"Skipping {file_name}, already up-to-date in S3.")
                        continue
                except s3.exceptions.ClientError:
                    # Object does not exist, so continue to upload
                    pass

                print(f"Processing {file_name} ({file_id}) updated {modified_time}")

                # Download from Google Drive (into memory)
                file_stream = io.BytesIO()
                request = service.files().get_media(fileId=file['id'])
                downloader = MediaIoBaseDownload(file_stream, request)
                done = False
                while not done:
                    status, done = downloader.next_chunk()
                    if status:
                        print(f"Download {int(status.progress() * 100)}%.")

                # Rewind the stream to the beginning after download
                file_stream.seek(0)
                
                # Check for the specific file name to handle character encoding
                if 'PBJ_Daily_Nurse_Staffing' in file_name:
                    print(f"Attempting to convert {file_name} from Windows-1252 to UTF-8.")
                    try:
                        # Decode the stream from Windows-1252, re-encode to UTF-8
                        decoded_stream = file_stream.read().decode('windows-1252', errors='replace')
                        utf8_stream = io.BytesIO(decoded_stream.encode('utf-8'))

                        # Upload the UTF-8 encoded stream to S3
                        s3.upload_fileobj(utf8_stream, BUCKET_NAME, s3_key, ExtraArgs={'Metadata': s3_metadata})
                        print(f"Uploaded and converted {file_name} to s3://{BUCKET_NAME}/{s3_key}")
                    except Exception as e:
                        print(f"Failed to convert {file_name} to UTF-8: {e}")
                        raise
                else:
                    # Upload the file stream directly to S3, along with metadata
                    s3.upload_fileobj(file_stream, BUCKET_NAME, s3_key, ExtraArgs={'Metadata': s3_metadata})
                    print(f"Uploaded {file_name} to s3://{BUCKET_NAME}/{s3_key}")

                file_count += 1
                
            page_token = results.get('nextPageToken', None)
            if not page_token:
                break # Exit the loop if no more pages
            
    except Exception as e:
        print(f"An error occurred during file processing: {e}")
        return {
            'statusCode': 500,
            'body': json.dumps('An error occurred during file processing.')
        }

    return {
        'statusCode': 200,
        'body': json.dumps(f"Successfully processed {file_count} files.")
    }