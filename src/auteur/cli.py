import click

@click.group()
@click.version_option()
def main():
    """Auteur Video Processing Agent CLI"""
    pass

@main.command()
@click.option('--config', default='config.json', help='Path to job configuration file.')
@click.option('--verbose', is_flag=True, help='Enable verbose logging.')
def worker(config, verbose):
    """Start the Auteur background processing worker."""
    print(f"Starting Auteur worker with config: {config} (verbose={verbose})")

@main.command()
@click.argument('job_id')
def status(job_id):
    """Check the status of a specific video processing job."""
    print(f"Checking status for job: {job_id}")

if __name__ == '__main__':
    main()
