import os
import optparse
import configparser
import time

import logging.config
from datetime import datetime, timedelta
import smtplib
from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart

import pytz
from dateutil.parser import parse as du_parse
from nfs_mount_utils import check_mount_exists, mount_nfs, test_docker_host_volume
from archive_utilities import xmrg_archive_utilities
from xmrgprocessing.xmrg_utilities import get_latest_remote_file_info, get_collection_date_from_filename

SCRIPT_DIRECTORY = os.path.dirname(os.path.realpath(__file__))
if os.getenv("DEBUG", False):
    LOGFILES_DIRECTORY = "./logfiles"
else:
    LOGFILES_DIRECTORY = "/logfiles"
'''
import sys
sys.path.append("./debug/pydevd-pycharm.egg")
import pydevd_pycharm
pydevd_pycharm.settrace('host.docker.internal',
                        port=4200,
                        stdoutToServer=True,
                        stderrToServer=True)
'''
def missing_data_scan(base_url,
                      scan_directory,
                      start_date,
                      end_date,
                      check_file_datetimes,
                      repository_data_duration_hours):

    xmrg_utils = xmrg_archive_utilities(scan_directory)
    results = xmrg_utils.scan_for_missing_data(start_date, end_date)
    #If we want to check if the source files are newer than what we downloaded.
    if check_file_datetimes:
        #check_file_timestamps(self, base_url, from_date, to_date)
        xmrg_utils.check_file_timestamps(base_url, start_date, end_date, repository_data_duration_hours)

    return results

def validate_mount(server, remote_path, local_mount_point):
    if not check_mount_exists(local_mount_point):
        return mount_nfs(server, remote_path, local_mount_point)
    return True

def fill_xmrg_gaps(base_url, base_archive_directory: str, files_to_fill: {}):
    xmrg_utils = xmrg_archive_utilities(base_archive_directory)
    for year in files_to_fill:
        for month in files_to_fill[year]:
            xmrg_utils.download_files(base_url, files_to_fill[year][month], True)

def send_email(password_ini, subject, message):
    password_config_file = configparser.ConfigParser()
    password_config_file.read(password_ini)
    user = password_config_file.get("email", "user")
    password = password_config_file.get("email", "password")
    host = password_config_file.get("email", "mailhost")
    fromaddr = password_config_file.get("email", "fromaddr")
    port = password_config_file.getint("email", "port")
    toaddr = password_config_file.get("email", "toaddrs")

    msg = EmailMessage()
    msg.set_content(message)
    msg['Subject'] = subject
    msg['From'] = fromaddr
    msg['To'] = toaddr
    try:
        # Use port 587 for STARTTLS (recommended)
        with smtplib.SMTP(host, port) as server:
            server.starttls() # Secure the connection
            server.login(user, password)
            server.send_message(msg)
        print("Email sent successfully!")
    except Exception as e:
        print(f"Error: {e}")

def check_remote_lag(url, allowable_remote_lag_hours, password_ini_file):
    logger = logging.getLogger()
    latest_remote_file_nfo = get_latest_remote_file_info(url)
    remote_file_date_time = get_collection_date_from_filename(latest_remote_file_nfo.url)
    remote_file_date_time = du_parse(remote_file_date_time).replace(tzinfo=pytz.UTC)
    now = datetime.now().astimezone(pytz.UTC)
    if remote_file_date_time < now - timedelta(hours=allowable_remote_lag_hours):
        message = f"Latest remote file: {latest_remote_file_nfo.url} is older than out allowable hours:"\
                    f" {allowable_remote_lag_hours}"
        logger.error(message)
        send_email(password_ini_file, "[XMRGArchive] Remote Lag Alert", message)
    return

def main():
    start_time = time.time()
    parser = optparse.OptionParser()

    parser.add_option("--ConfigFile", dest="config_file",
                      help="Configuration file for the script.")
    parser.add_option("--LogConfigFile", dest="log_config_file",
                      help="Logging configuration file.")
    parser.add_option("--FillGaps", dest="fill_gaps",
                      help="Will look and fill gaps from the last 72 hours. Currently "\
                        "the SERFC web directory only keeps last 72 hours of data.",
                        action="store_true", default=False)
    parser.add_option("--MissingFilesReport", dest="missing_files_report",
                      help="Flag that will go through the archive directories and check if there are"
                           "missing files.", action="store_true", default=False)
    parser.add_option("--StartDate", dest="start_date",
                      help="Date to start processing.", default=datetime.now() - timedelta(hours=72))
    parser.add_option("--EndDate", dest="end_date",
                      help="Date to start processing.", default=datetime.now())
    parser.add_option("--ArchiveInfoReport", dest="archive_info_report",
                      help="Flag that goes through the archive creating statistics.", action="store_true", default=False)
    parser.add_option("--ArchiveInfoDirectory", dest="archive_info_directory",
                      help="Directory to save the archive stats to.", default=None)
    parser.add_option("--CheckRemoteFilesForLag", dest="check_remote_lag",
                      help="Flag that will check if the remote directory is lagging/no longer updating files.", action="store_true", default=False)

    (options, args) = parser.parse_args()

    config_file = configparser.ConfigParser()
    config_file.read(options.config_file)

    logging.config.fileConfig(options.log_config_file)
    logger = logging.getLogger(__name__)

    logger.info("Log file opened.")

    #Get NFS settings
    #nfs_server = config_file.get("nfs", "nfs_server_ip")
    #nfs_share = config_file.get("nfs", "nfs_directory")
    password_ini_file = config_file.get("directories", "password_file")
    #Get HTTP download url
    local_mount = config_file.get("directories", "local_mount_directory")
    base_url = config_file.get("xmrg", "download_url")
    #Get the number of hours of historical data stored at the endpoint.
    repository_data_duration_hours = config_file.getint("xmrg", "remote_repository_data_duration_hours")
    allowable_remote_lag_hours = config_file.getint("xmrg", "allowable_remote_lag_hours")

    start_date = options.start_date
    if type(start_date) != datetime:
        start_date = du_parse(options.start_date)
    end_date = options.end_date
    if type(end_date) != datetime:
        end_date = du_parse(options.end_date)
    base_xmrg_directory = config_file.get("directories", "xmrg_data_directory")
    #if validate_mount(nfs_server, nfs_share, local_mount):
    check_file_timestamps = True
    files = os.listdir("./")
    logger.debug(f"Files at root: {files}")
    #Check if the logfiles volume is writable
    if not test_docker_host_volume(LOGFILES_DIRECTORY):
        logger.error(f"Logfile directory: {LOGFILES_DIRECTORY} is not writable.")

    if options.check_remote_lag:
        url = f"{base_url}?C=M;O=D"
        check_remote_lag(url, allowable_remote_lag_hours, password_ini_file)

    if test_docker_host_volume(local_mount):
        if options.missing_files_report:
            missing_data_scan(base_url,
                              base_xmrg_directory,
                              start_date,
                              end_date,
                              check_file_timestamps,
                              repository_data_duration_hours)
        if options.fill_gaps:
            results = missing_data_scan(base_url,
                                        base_xmrg_directory,
                                        start_date,
                                        end_date,
                                        check_file_timestamps,
                                        repository_data_duration_hours)
            logger.info(f"The following files are missing between: {start_date.strftime('%Y-%m-%d %H:%M:%S''')} and "
                        f"{end_date.strftime('%Y-%m-%d %H:%M:%S''')}: {results}")
            fill_xmrg_gaps(base_url, base_xmrg_directory, results)
        if options.archive_info_report:
            xmrg_utils = xmrg_archive_utilities(base_xmrg_directory)
            archive_info_file = os.path.join(options.archive_info_directory, "archive_info.json")
            xmrg_utils.create_archive_information(archive_info_file, None, None)

    logger.info(f"Processing finished in {round(time.time() - start_time, 2)} seconds.")
    logger.info("Logfile closed.")
    return

if __name__ == "__main__":
    main()